<script lang="ts">
	/**
	 * Which model she answers with (the theme's composer model selector): a chip with the cube and
	 * the model's name, opening upward into the shared menu — one heading per endpoint, each model
	 * with its id and host under its name, the brass check on the one in use.
	 *
	 * Global, not per chat: it is the active endpoint and model, the same thing Settings → Models
	 * activates. That is the instance's `config.toml`, and an admin writes it (ADR 27, ADR 28), so
	 * only an admin gets the menu. Everybody else sees the same chip disabled with the model she
	 * runs on: a picker whose every choice would answer 403 is a door painted on a wall — the
	 * reason the Models screen is not offered to them either. With nothing registered an admin
	 * gets the way to the screen that fixes it.
	 *
	 * `${provider}::${model}` is safe to split on the first `::`: a provider name is restricted to
	 * [a-z0-9_-] (`validate_provider_name`), so it can never contain `::`, while a model id could.
	 */
	import type { Provider } from '$lib/api/client';
	import { t } from '$lib/i18n';
	import Button from './ui/Button.svelte';
	import Chip from './ui/Chip.svelte';
	import Selector, { type Choice } from './ui/Selector.svelte';

	interface Props {
		providers: Provider[];
		activeProvider: string;
		/** Whether this person may change the instance's model (ADR 27): an admin, nobody else. */
		admin?: boolean;
		onmodel: (providerName: string, modelId: string) => void;
		onsettings: () => void;
	}

	let { providers, activeProvider, admin = false, onmodel, onsettings }: Props = $props();

	function host(url: string): string {
		try {
			return new URL(url).host;
		} catch {
			return url;
		}
	}

	const choices = $derived<Choice[]>(
		providers.flatMap((entry) =>
			entry.models.map((model) => ({
				value: `${entry.name}::${model.id}`,
				label: model.name,
				description: `${model.id} · ${host(entry.base_url)}`,
				group: entry.name,
				icon: 'cube' as const
			}))
		)
	);

	const activeEntry = $derived(
		providers.find((provider) => provider.name === activeProvider) ?? null
	);
	const active = $derived(
		activeEntry?.active_model ? `${activeEntry.name}::${activeEntry.active_model}` : ''
	);
	const activeName = $derived(
		activeEntry?.models.find((model) => model.id === activeEntry.active_model)?.name ?? ''
	);

	function choose(value: string) {
		const at = value.indexOf('::');
		onmodel(value.slice(0, at), value.slice(at + 2));
	}
</script>

{#if !admin}
	<!-- Drawn, not hidden: which model she answers with is a fact about the reply, and the cube
	     keeps the toolbar's shape. Disabled, because changing it writes the instance's
	     `config.toml`, which is an admin's to write (ADR 27) — the tooltip says so. -->
	<Chip
		icon="cube"
		disabled
		hint={t.composer.modelAdminOnly}
		label={t.composer.modelReadOnly(activeName || t.composer.noModel)}
	>
		{activeName || t.composer.noModel}
	</Chip>
{:else if choices.length}
	<Selector
		look="chip"
		icon="cube"
		{choices}
		value={active}
		label={t.composer.model}
		placement="above"
		align="end"
		onchange={choose}
	/>
{:else}
	<Button variant="ghost" size="sm" icon="cube" onclick={onsettings}>{t.composer.noModel}</Button>
{/if}
