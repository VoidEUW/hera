<script lang="ts">
	/**
	 * One conversation: the messages, the turn arriving, the composer.
	 *
	 * Everything on screen comes from the event list — the live one while a turn is streaming,
	 * and the persisted one the instant it finishes. Nothing here parses text.
	 */
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { untrack } from 'svelte';
	import { api, type ArtifactSummary } from '$lib/api/client';
	import { artifactOf } from '$lib/api/events';
	import { headingOf } from '$lib/artifacts';
	import ArtifactDrawer from '$lib/components/ArtifactDrawer.svelte';
	import Backdrop from '$lib/components/Backdrop.svelte';
	import ChatMenu from '$lib/components/ChatMenu.svelte';
	import Composer from '$lib/components/Composer.svelte';
	import Message from '$lib/components/Message.svelte';
	import FindBar from '$lib/components/FindBar.svelte';
	import ContextMeter from '$lib/components/ui/ContextMeter.svelte';
	import IconButton from '$lib/components/ui/IconButton.svelte';
	import Selector from '$lib/components/ui/Selector.svelte';
	import Skeleton from '$lib/components/ui/Skeleton.svelte';
	import Topbar from '$lib/components/ui/Topbar.svelte';
	import { t } from '$lib/i18n';
	import { keys } from '$lib/keys';
	import { Placeholder } from '$lib/loading.svelte';
	import { artifacts } from '$lib/stores/artifacts.svelte';
	import { ChatSession } from '$lib/stores/chat.svelte';
	import { workspace } from '$lib/stores/workspace.svelte';

	const session = new ChatSession();

	let scroller = $state<HTMLElement | null>(null);
	/** The find bar (⌘F) is open. */
	let finding = $state(false);
	let listing = $state<ArtifactSummary[]>([]);
	const published = $derived(listing.length);

	/** How full the context window is: the active model's declared `context_length` against the
	 * last exchange's token usage. No meter at all when the model declares no length — a meter
	 * pinned at a guessed ceiling says something nobody knows (ADR 16's rule for the memory
	 * budget, again). */
	const contextLimit = $derived.by(() => {
		const entry = workspace.providers.find((p) => p.name === workspace.activeProvider);
		return entry?.models.find((m) => m.id === entry.active_model)?.context_length ?? null;
	});

	/** The shape of a conversation while it is being fetched, on the same beat as the rail's.
	 *
	 * Two turns rather than a remembered count: the transcript is pinned to its own bottom and
	 * sits between a fixed header and a fixed composer, so what it holds is the reading column,
	 * not the page's furniture. Getting the number of turns right would buy a scroll offset
	 * nobody is looking at yet. */
	const settling = new Placeholder(true);
	$effect(() => settling.set(!session.loaded));
	$effect(() => () => settling.stop());
	const waiting = $derived(settling.shown);

	// Deliberately not $state. Assigning scrollTop fires a scroll event, which sets this, which
	// would re-run the effect below, which assigns scrollTop again -- a loop Svelte terminates
	// by giving up on rendering. Nothing displays it, so plain state is all it needs to be.
	let pinned = true;

	/** Which conversation has already been opened, so the effect below does not open it twice.
	 *
	 * Not a nicety. `page.params` settles in more than one step during a navigation, so the
	 * effect can re-run with the same id — and a second `open()` calls `session.reset()`, which
	 * aborts the turn the first one started, after `takeHandoff()` has already handed the
	 * message over and cleared it. The sentence somebody typed on the start screen is gone and
	 * nothing says so ([issue #122](https://github.com/VoidEUW/hera/issues/122)). It is rare and
	 * load-dependent, which is why it surfaced as a flaky test rather than a bug report.
	 *
	 * `untrack` for the same reason `project/[id]` uses it: this both reads and writes state the
	 * effect depends on, which is the shape that ends in `effect_update_depth_exceeded`. */
	let opened = $state<string | null>(null);

	$effect(() => {
		const id = page.params.id;
		if (!id || untrack(() => opened) === id) return;
		untrack(() => (opened = id));
		void open(id);
	});

	async function open(id: string) {
		// A drawer belongs to the conversation it was opened from, so walking to another one
		// closes it rather than leaving somebody else's page beside this transcript.
		artifacts.leave();
		// Everything after this belongs to *this* conversation, and `send` goes to whichever
		// chat the session currently holds -- so a load that was overtaken has to stop here
		// rather than put the message a chat was started with into the one that overtook it.
		if (!(await session.open(id))) {
			// A load that did not finish must not leave somebody's first sentence in the store
			// for a later conversation to pick up (#136). `discardHandoff` is keyed by chat, so
			// this can only ever discard a message written for *this* conversation, and one
			// belonging to another chat is untouched.
			//
			// Discarding rather than holding it is the deliberate choice. Holding would mean
			// carrying a sentence for a chat that cannot be read, and `opened` above means no
			// retry is coming; the honest outcome is that the person is told the chat did not
			// open, and gets to type it again.
			workspace.discardHandoff(id);
			return;
		}
		// Taken *after* the load, and only by the one that won it. `takeHandoff` clears as it
		// reads, so whoever takes it owns it: a load that takes it and then loses the race has
		// stranded somebody's first sentence in a store nobody will read again.
		//
		// It used to be taken before the load, guarding against a second effect run for this
		// same id sending it twice. `opened` above now stops that run happening at all, which is
		// what makes this order safe -- the only other caller is a navigation to a *different*
		// chat, and that one has already made this load return false on the line above.
		//
		// Keyed by chat, so a message written for this conversation is the only one it can take
		// (#136). That is what makes the failure path above safe to reach: the handoff cannot
		// outlive its chat and land in the next one.
		const first = workspace.takeHandoff(id);
		if (first) await session.send(first.text, first.files);
		await reopenIfPublished(id);
	}

	/** Coming back to a conversation that already published something reopens the drawer on it,
	 * the same door a fresh artifact opens for itself mid-turn -- without this, the only way
	 * back in is the header button, and the person has to already know it is worth clicking.
	 *
	 * It opens with no filename, which means *pick one*: the drawer chooses the most recently
	 * written file once its own listing lands. Choosing here instead would mean fetching the same
	 * listing twice to answer the same question.
	 *
	 * **Never over an open drawer.** A turn that publishes while this is in flight opens the
	 * drawer on the file it just made (`noticed`), and this landing afterwards would hand the
	 * choice back -- taking the page away the moment it arrived. Checked on both sides of the
	 * request, because that is the gap the turn streams through. */
	async function reopenIfPublished(id: string) {
		if (artifacts.open) return;
		try {
			const found = await api.artifacts(id);
			// `page.params.id` rather than `session.chat?.id`: a faster later switch may have
			// moved both on by the time this resolves, and neither should show for the old id.
			if (found.length && page.params.id === id && !artifacts.open) artifacts.show(id, null);
		} catch {
			/* the transcript is what matters; failing to reopen is not an error */
		}
	}

	// How many artifacts this conversation has, for the control in the header. Re-read when
	// something published changes, so a page made in the turn you are watching is reachable
	// without a reload — and so an artifact made nine turns ago can be opened without scrolling
	// back to the card that made it.
	$effect(() => {
		const id = session.chat?.id;
		void artifacts.version;
		if (!id) {
			listing = [];
			return;
		}
		let current = true;
		api
			.artifacts(id)
			.then((found) => {
				if (current) listing = found;
			})
			.catch(() => {
				/* the transcript is what matters; a count that could not be read is not an error */
			});
		return () => {
			current = false;
		};
	});

	// Anything published in the turn now streaming makes every view of an artifact look again,
	// and a page she has just finished writing opens beside the conversation. Read off the
	// events rather than passed through a callback, because the same events arrive twice — live,
	// and again as the persisted list at `done` — and both have to end up saying the same thing.
	//
	// **The `untrack` is not optional, and leaving it out is a blank page.** `noticed` bumps a
	// counter, and `counter += 1` *reads* it: without this, `artifacts.version` becomes a
	// dependency of the effect that writes it, and Svelte gives up rendering the page with
	// `effect_update_depth_exceeded` and nothing on screen to say why. That is the third time
	// this project has met that failure, in its second shape.
	$effect(() => {
		const arriving = session.draft;
		const id = session.chat?.id ?? null;
		untrack(() => {
			for (const event of arriving) {
				if (event.type !== 'tool_result') continue;
				const { call_id, tool } = event as { call_id: string; tool: string };
				artifacts.noticed(id, call_id, tool, artifactOf(event));
			}
		});
	});

	// Follow the answer down, but only while the person is already at the bottom. Yanking the
	// view back while they are reading something further up is the rudest thing a streaming
	// interface can do.
	$effect(() => {
		void session.draft;
		void session.messages;
		if (pinned && scroller) scroller.scrollTop = scroller.scrollHeight;
	});

	/** Keep following when the transcript grows *after* the events did.
	 *
	 * An inline artifact is fetched by name, so a chart arrives a moment after the event that
	 * announced it and is suddenly 300 px tall — by which time the effect above has already run,
	 * and the sentence underneath it has been pushed out of sight. Watching the size of the
	 * content covers that, and every later thing with the same shape.
	 *
	 * Plain DOM rather than reactive state on purpose: this callback assigns `scrollTop` and
	 * reads nothing Svelte is tracking, so it cannot be the update loop that has cost this
	 * project an afternoon twice. */
	function follows(node: HTMLElement) {
		const watcher = new ResizeObserver(() => {
			if (pinned && scroller) scroller.scrollTop = scroller.scrollHeight;
		});
		watcher.observe(node);
		return { destroy: () => watcher.disconnect() };
	}

	// Fold the chat's new title back into the rail. Keyed on the title so a re-render does not
	// keep rewriting the same list.
	$effect(() => {
		const chat = session.chat;
		if (chat) untrack(() => workspace.touch(chat));
	});

	function onscroll() {
		if (!scroller) return;
		const distance = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
		pinned = distance < 80;
	}

	/** The side view's toggle, and the chord that mirrors it. With nothing published there is no
	 * toggle on screen, so the chord declines too. */
	function toggleSideView(): boolean {
		const chat = session.chat;
		if (!chat || !published) return false;
		if (artifacts.open) artifacts.ask(() => artifacts.close());
		else artifacts.show(chat.id, artifacts.name);
		return true;
	}

	// The chords of this screen, held only while it is on screen (#112). Escape closes the find
	// bar first and the side view after it — what is nearest the hand goes first.
	$effect(() => {
		const off = [
			keys.on('chat.find', () => {
				if (!session.chat) return false;
				finding = true;
			}),
			keys.on('chat.sideView', toggleSideView),
			keys.onEscape(() => {
				if (!finding) return false;
				finding = false;
			}, 20),
			keys.onEscape(() => {
				if (!artifacts.open) return false;
				artifacts.ask(() => artifacts.close());
			}, 10)
		];
		return () => off.forEach((undo) => undo());
	});

	/** Delete the conversation on screen and go to the start screen, as the rail does when the
	 * chat it is deleting is the one you are in. */
	async function removeChat() {
		const chat = session.chat;
		if (!chat) return;
		if (await workspace.deleteChat(chat.id)) await goto(resolve('/'));
	}

	function answer(callId: string, allow: boolean, remember: boolean) {
		void session.answer([callId], allow, remember);
	}

	function reply(callId: string, answers: string[]) {
		void session.reply(callId, answers);
	}
</script>

<!-- What a turn looks like before it arrives: her question, then her answer. The bubble is one
     block because that is what a bubble is; the prose is lines, because that is what prose is. -->
{#snippet waitingTurn()}
	<div class="held-mine"><Skeleton rows={1} height={45} widths={[62]} /></div>
	<div class="held-hers"><Skeleton rows={4} height={16} gap={9} widths={[100, 96, 100, 58]} /></div>
{/snippet}

<Topbar title={session.chat?.title || t.empty.title} onmenu={() => (workspace.railOpen = true)}>
	{#if contextLimit && session.chat}
		<ContextMeter used={session.context ?? 0} limit={contextLimit} />
	{/if}
	{#if published && session.chat}
		<!-- The way back to something published nine turns ago: the count while the side view is
		     shut, the open file's name while it is open, and the list is the way to another. -->
		<Selector
			look="chip"
			icon="file"
			choices={listing.map((file) => ({
				value: file.name,
				label: headingOf(file.name),
				icon: 'file' as const
			}))}
			value={artifacts.open ? (artifacts.name ?? '') : ''}
			label={t.artifact.panel}
			placeholder={t.artifact.count(published)}
			align="end"
			onchange={(name) => {
				const chat = session.chat;
				if (!chat) return;
				if (artifacts.open && artifacts.name === name) artifacts.show(chat.id, name);
				else artifacts.ask(() => artifacts.show(chat.id, name));
			}}
		/>
		<IconButton
			icon="panelR"
			label={t.artifact.toggle}
			keyId="chat.sideView"
			on={artifacts.open}
			aria-pressed={artifacts.open}
			onclick={toggleSideView}
		/>
	{/if}
	{#if session.chat}
		<IconButton
			icon="search"
			label={t.find.label}
			keyId="chat.find"
			on={finding}
			aria-pressed={finding}
			onclick={() => (finding = !finding)}
		/>
	{/if}
	{#if session.chat}
		<ChatMenu chatId={session.chat.id} {published} ondelete={removeChat} />
	{/if}
</Topbar>

{#if finding}
	<FindBar root={scroller} onclose={() => (finding = false)} />
{/if}

<!-- The conversation and the drawer are side by side rather than stacked, which is the whole
     point of a drawer: you keep working with it open — reading the page, asking for a change,
     watching it change. A modal would cover the thing you are talking about. -->
<div class="split">
	<div class="conversation">
		<Backdrop />

		<div class="scroll" bind:this={scroller} {onscroll}>
			<div class="column" use:follows>
				{#if waiting}
					<div class="held" role="status" aria-busy="true" aria-label={t.chat.loading}>
						{@render waitingTurn()}
						{@render waitingTurn()}
					</div>
				{:else}
					<div class="turns">
						{#if session.error}
							<p class="error">{session.error}</p>
						{/if}

						{#each session.messages as message (message.id)}
							<Message
								role={message.role}
								content={message.content}
								attachments={message.attachments}
								events={message.events}
								chatId={session.chat?.id ?? null}
								busy={session.busy}
								onanswer={answer}
								onreply={reply}
								onredo={(text) => session.redo(message.id, text)}
							/>
						{/each}

						{#if session.pending !== null}
							<Message role="user" content={session.pending} attachments={session.pendingFiles} />
						{/if}

						{#if session.draft.length || session.streaming}
							<Message
								role="assistant"
								events={session.draft}
								chatId={session.chat?.id ?? null}
								streaming={session.streaming}
								busy={session.busy}
								onanswer={answer}
								onreply={reply}
								onretry={() => session.retry()}
							/>
						{/if}

						{#if !session.messages.length && !session.draft.length && !session.pending}
							<p class="empty">{t.empty.chat}</p>
						{/if}
					</div>
				{/if}
			</div>
		</div>

		<div class="foot">
			<div class="column">
				<Composer
					autofocus
					placeholder={t.composer.reply}
					busy={session.busy}
					cancelling={session.cancelling}
					blocked={session.blocked}
					profiles={workspace.profiles}
					profileId={session.chat?.profile_id ?? null}
					providers={workspace.providers}
					activeProvider={workspace.activeProvider}
					admin={workspace.account?.role === 'admin'}
					servers={workspace.servers}
					chatSkills={session.chat?.pinned_skills ?? []}
					onsend={(text, files) => session.send(text, files)}
					onstop={() => void session.cancel()}
					onmodel={(name, modelId) => workspace.useProvider(name, modelId)}
					onreasoning={(name, modelId, value) => workspace.setReasoningEffort(name, modelId, value)}
					onthinking={(name, modelId, on) => void workspace.setThinking(name, modelId, on)}
					onbudget={(name, modelId, tokens) =>
						void workspace.setThinkingBudget(name, modelId, tokens)}
					onsettings={(section) => workspace.openSettings(section)}
					onskills={(names) => session.pinSkills(names)}
				/>
			</div>
		</div>
	</div>

	<!-- `!waiting` as well as `open`: a panel that takes half the width away from a transcript
	     that is still a placeholder has rearranged the screen twice before anybody has read
	     anything on it. It opens once the conversation is there, and `ArtifactDrawer` takes its
	     width over a beat rather than all at once. -->
	{#if artifacts.open && session.chat && !waiting}
		<ArtifactDrawer chatId={session.chat.id} />
	{/if}
</div>

<style>
	/* The conversation keeps its own column and its own scrolling; the drawer takes width from
	   beside it rather than from over it. `min-width: 0` on the conversation is what stops a
	   long line in the transcript refusing to give the drawer its room. */
	.split {
		display: flex;
		flex: 1;
		min-height: 0;
	}

	.conversation {
		position: relative;
		isolation: isolate;
		display: flex;
		flex-direction: column;
		flex: 1;
		min-width: 0;
	}

	.scroll {
		flex: 1;
		min-height: 0;
		overflow-y: auto;
		padding: 8px 24px 24px;
	}

	/* The reading column is the measure itself, so her prose fills it instead of stopping short
	   of the edge every other thing in the conversation reaches. */
	.column {
		width: min(var(--column), 100%);
		margin: 0 auto;
	}

	.foot {
		flex: none;
		padding: 12px 24px max(20px, env(safe-area-inset-bottom));
		background: linear-gradient(to top, var(--ground) 70%, transparent);
	}

	/* On a phone 24px a side is an eighth of the screen spent on margin (#41); 12px put the text
	   against the glass. */
	@media (max-width: 780px) {
		.scroll {
			padding-inline: 18px;
			/* The end of the transcript is the end of the scroll: it does not hand the gesture on to
			   the page, which on iOS would move the bar and the composer with it. */
			overscroll-behavior: contain;
		}

		.foot {
			padding-inline: 18px;
			padding-bottom: max(12px, env(safe-area-inset-bottom));
		}
	}

	/* The conversation arrives where its shape was, rather than replacing it between frames. */
	.turns {
		animation: fade var(--fade) var(--ease);
	}

	@keyframes fade {
		from {
			opacity: 0;
		}
	}

	/* The same 22px the real messages sit in (`Message.svelte`'s `.mine`), so the conversation
	   lands where its shape was rather than a little above or below it. */
	.held-mine {
		display: flex;
		justify-content: flex-end;
		margin: 22px 0;
	}

	/* The measure a bubble is allowed (`Message.svelte`'s `.bubble`), given explicitly: a
	   percentage width inside a flex item that sizes to its content resolves against nothing
	   and comes out zero, which is a bubble you cannot see. */
	.held-mine :global(.skeleton) {
		width: min(46ch, 100%);
	}

	.held-hers {
		margin: 22px 0;
	}

	.held-mine :global(.bar) {
		border-radius: var(--radius-lg);
	}

	.empty,
	.error {
		margin: 40px 0;
		font-family: var(--font-body);
		font-size: 16px;
		color: var(--text-muted);
	}

	.error {
		color: var(--danger);
	}
</style>
