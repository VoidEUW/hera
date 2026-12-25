"""Two people on one Hera, in a real browser (ADR 28).

The admin opens registration and leaves a conversation and a memory behind; a second person
registers on the sign-in card and finds none of it — and none of the instance's screens either.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from e2e_support import Served

from hera_core.config import ModelEntry
from hera_core.config import load as load_config
from hera_core.config import save as save_config
from hera_core.settings import CoreSettings

playwright = pytest.importorskip(
    "playwright.sync_api", reason="playwright is not installed; run `uv run playwright install`"
)

pytestmark = pytest.mark.e2e


def as_admin(server: Served, method: str, path: str, payload: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{server}/api/v1{path}",
        data=json.dumps(payload).encode(),
        headers={"content-type": "application/json", **server.headers},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=10) as answer:
        return dict(json.load(answer))


@pytest.fixture
def page(server: Served) -> Any:
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        # Not signed in: this browser is the second person.
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        opened = context.new_page()
        try:
            yield opened
        finally:
            context.close()
            browser.close()


def test_a_second_person_sees_nothing_of_the_first(server: Served, page: Any) -> None:
    expect = playwright.expect

    chat = as_admin(server, "POST", "/chats", {"title": "The admin's own plans"})
    as_admin(server, "PATCH", "/instance", {"registration": "open"})
    owner = str(CoreSettings().owner_id)
    memories = Path(os.environ["HERA_HOME"]) / "users" / owner / "memories"
    memories.mkdir(parents=True, exist_ok=True)
    (memories / "likes-tea.md").write_text("---\ndescription: Tea\n---\nThey drink tea.\n")

    page.goto(f"{server}/login", wait_until="networkidle")
    page.get_by_role("radio", name="Register").click()
    page.get_by_label("Name").fill("Ben")
    page.get_by_label("Email").fill("ben@example.org")
    page.get_by_label("Password").fill("a long password")
    page.get_by_role("button", name="Create account").click()
    page.wait_for_url(re.compile(r"/$"))
    expect(page.get_by_role("button", name=re.compile(r"Ben — Settings$"))).to_be_visible()

    # Not in the rail, not at its address, not through the API.
    expect(page.get_by_text("The admin's own plans")).to_have_count(0)
    assert page.request.get(f"{server}/api/v1/chats/{chat['id']}").status == 404
    assert page.request.get(f"{server}/api/v1/memories").json() == []

    # The instance's routes refuse; their screens are not offered at all.
    elsewhere = {"base_url": "http://elsewhere"}
    assert page.request.delete(f"{server}/api/v1/servers/anything").status == 403
    assert page.request.patch(f"{server}/api/v1/providers/local", data=elsewhere).status == 403
    page.get_by_role("button", name=re.compile(r"— Settings$")).click()
    nav = page.get_by_role("navigation", name="Settings")
    expect(nav.get_by_role("button", name="Mind")).to_be_visible()
    for screen in ("Models", "Servers", "Skills"):
        expect(nav.get_by_role("button", name=screen)).to_have_count(0)

    # Their mind is theirs, and the instance's regions in it are read-only.
    nav.get_by_role("button", name="Mind").click()
    expect(page.get_by_role("textbox", name="Safety")).to_be_disabled()
    expect(page.get_by_role("textbox", name="Tone")).to_be_enabled()


def test_a_user_sees_the_model_but_not_the_admins_model_controls(server: Served, page: Any) -> None:
    """Which model she runs on is a fact for everybody; choosing it is the admin's (#273).

    Changing the active model or its reasoning options writes the instance's ``config.toml``
    (ADR 27, ADR 28), and those provider routes answer 403 to a user. The composer used to draw
    both controls for everybody anyway, so a user picked another model and the server refused.
    Now the model is shown read-only and its controls are drawn for an admin only.
    """
    expect = playwright.expect

    # A second model to switch to, and a reasoning vocabulary declared on the active one so the
    # composer has a reasoning control to draw (the shape usually arrives from a probed server).
    config = load_config()
    entry = config.providers[0]
    active = next(model for model in entry.models if model.id == entry.active_model)
    entry = entry.with_model(
        active.model_copy(update={"thinking": {"efforts": ["low", "high"]}})
    ).with_model(ModelEntry(id="second-model", name="Second Model"))
    save_config(config.with_provider(entry))
    as_admin(server, "PATCH", "/instance", {"registration": "open"})

    # The admin still has the picker and the reasoning choice.
    assert page.context.browser is not None
    admin_context = page.context.browser.new_context(viewport={"width": 1440, "height": 900})
    server.sign_in(admin_context)
    admin = admin_context.new_page()
    try:
        admin.goto(server, wait_until="networkidle")
        picker = admin.get_by_role("button", name="Model", exact=True)
        expect(picker).to_be_enabled()
        picker.click()
        expect(admin.locator('[role="menu"] [role="menuitemradio"]')).to_have_count(2)
        admin.keyboard.press("Escape")
        expect(admin.get_by_role("button", name="Reasoning", exact=True)).to_be_visible()
    finally:
        admin_context.close()

    page.goto(f"{server}/login", wait_until="networkidle")
    page.get_by_role("radio", name="Register").click()
    page.get_by_label("Name").fill("Ben")
    page.get_by_label("Email").fill("ben@hera.test")
    page.get_by_label("Password").fill("a long password")
    page.get_by_role("button", name="Create account").click()
    page.wait_for_url(re.compile(r"/$"))

    model = page.get_by_role("button", name=re.compile(r"^Model: "))
    expect(model).to_be_visible()
    expect(model).to_be_disabled()
    expect(model).to_contain_text(active.name)
    # Clicking it opens nothing: it is a label now, not a menu that ends in a 403.
    model.click(force=True)
    expect(page.locator('[role="menu"]')).to_have_count(0)
    expect(page.get_by_role("button", name="Reasoning", exact=True)).to_have_count(0)

    # The same on a chat page, which mounts its own composer.
    created = page.request.post(f"{server}/api/v1/chats", data={})
    assert created.ok
    page.goto(f"{server}/chat/{created.json()['id']}", wait_until="networkidle")
    expect(page.get_by_role("button", name=re.compile(r"^Model: "))).to_be_disabled()
    expect(page.get_by_role("button", name="Reasoning", exact=True)).to_have_count(0)
