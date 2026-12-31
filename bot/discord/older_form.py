"""What is kept of a message from before the event log, and how it is read back.

``stored`` makes the form out of Discord's own JSON, for ``older.db``. It is
Discord's message made smaller, and not what the app shows of it: the rules in
``bot/discord/older.py`` will change again, and once Discord is left nobody can
read a message a second time.

``message`` gives back an object that ``older.read`` takes like one of
discord.py's.

Everything goes through the filter before it is kept. In a card a string is
filtered behind what ``older.read`` puts in front of it: a word like "Tx hash"
says that the number after it is no key, and the word is in another field.

Design note: ``docs/design/older-copy.md``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlsplit

import discord

from bot.platform.redact import PLAIN_MARKER, redact_secrets
from bot.store.older_store import Stored

_PLACE = re.compile(r"<#(\d+)>")


# --- The filter ---


def hide(text: str, behind: str = "") -> str:
    """Filtered. ``behind``: what stands in front of it where it is shown,
    filtered already."""
    if not behind or not text:
        return redact_secrets(text)
    start, whole = redact_secrets(behind), redact_secrets(behind + text)
    # When it does not start the same, what was hidden begins in front of the text.
    return whole[len(start):] if whole.startswith(start) else PLAIN_MARKER


def filtered(form: Any) -> Any:
    """Every string in it through the filter, names included. A second time
    changes nothing, unless a key was stored in between: that is how
    ``older_copy.py compare`` looks for one."""
    if isinstance(form, str):
        return hide(form)
    if isinstance(form, list):
        return [filtered(value) for value in form]
    if not isinstance(form, dict):
        return form
    found = {hide(name): filtered(value) for name, value in form.items() if name != "cards"}
    if found.get("text") != form.get("text") and "lengths" not in form:
        # A long answer is known by how long its pieces were.
        found["lengths"] = [len(form["text"]), len(form["text"].partition("\n")[0])]
    if "cards" in form:
        text = found.get("text")
        found["cards"] = [_card_filtered(card, f"{text}\n\n" if text else "") for card in form["cards"]]
    return found


def _card_filtered(card: Mapping[str, Any], behind: str) -> dict[str, Any]:
    """In the order the reader puts a card together (``older._card_text``)."""
    found = filtered({name: value for name, value in card.items() if name not in ("title", "text", "fields")})
    if "title" in card:
        found["title"] = hide(card["title"], f"{behind}**")
        behind += f"**{found['title']}**\n\n"
    if "text" in card:
        found["text"] = hide(card["text"], behind)
        behind += f"{found['text']}\n\n"
    if "fields" in card:
        found["fields"] = []
        for field in card["fields"]:
            apart = field.get("inline") or field["name"] == "Stats"    # those are not in the text
            front = "**" if apart else f"{behind}**"
            name = hide(field["name"], front)
            value = hide(field["value"], f"{front}{name}**\n")
            if not apart:
                behind = f"{front}{name}**\n{value}\n\n"
            found["fields"].append({**field, "name": name, "value": value})
    return found


# --- The form ---


def _text(value: Any) -> str:
    """A lone half of a pair can't be written to a file."""
    return ("" if value is None else str(value)).encode("utf-8", "replace").decode("utf-8")


def _some(**facts: Any) -> dict[str, Any]:
    """Without what is not there, since most messages have little of it."""
    return {name: value for name, value in facts.items() if value not in (None, "", [], {}, False)}


def _person(user: Mapping[str, Any]) -> str:
    return _text(user.get("global_name") or user.get("username"))


def _file(raw: Mapping[str, Any]) -> dict[str, Any]:
    return _some(id=_text(raw.get("id")), name=_text(raw.get("filename")), size=raw.get("size"),
                 width=raw.get("width"), height=raw.get("height"), kind=_text(raw.get("content_type")),
                 secs=raw.get("duration_secs"))


def _picture(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """That there is one. Its address would not work for long."""
    if not raw or not raw.get("url"):
        return None
    try:
        name = PurePosixPath(unquote(urlsplit(str(raw["url"])).path)).name
    except ValueError:
        name = ""
    return {"name": _text(name)} | _some(width=raw.get("width"), height=raw.get("height"))


def _card(raw: Mapping[str, Any]) -> dict[str, Any]:
    fields = [{"name": _text(f.get("name")), "value": _text(f.get("value"))} | _some(inline=bool(f.get("inline")))
              for f in raw.get("fields") or ()]
    color = raw.get("color")
    return ({"type": _text(raw.get("type") or "rich")}
            | _some(title=_text(raw.get("title")), text=_text(raw.get("description")), link=_text(raw.get("url")),
                    fields=fields, author=_text((raw.get("author") or {}).get("name")),
                    footer=_text((raw.get("footer") or {}).get("text")),
                    image=_picture(raw.get("image")), thumbnail=_picture(raw.get("thumbnail")))
            | ({} if color is None else {"color": color}))    # 0 is black


def _buttons(raw: Mapping[str, Any]) -> list[list[dict[str, Any]]]:
    rows = [[_some(id=_text(item.get("custom_id")), label=_text(item.get("label"))) for item in row.get("components") or ()]
            for row in raw.get("components") or ()]
    return [row for row in rows if any(row)]


def _words(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Text, files and cards: what a message has, and one that was passed on too."""
    return _some(text=_text(raw.get("content")), files=[_file(f) for f in raw.get("attachments") or ()],
                 cards=[_card(c) for c in raw.get("embeds") or ()])


def stored(raw: Mapping[str, Any], *, sent: str | None = None, places: Mapping[str, str] | None = None) -> str:
    """``raw`` as Discord's API gives it. ``sent``: the id the app sent it with.
    ``places``: the names of channels and threads by their id, for the ones it
    names. Raises when the filter does, and then nothing of it may be kept."""
    author = raw.get("author") or {}
    text = str(raw.get("content") or "")
    named = {id_: _text(places[id_]) for id_ in _PLACE.findall(text) if id_ in places} if places else {}
    reply = raw.get("message_reference") or {}
    form = {
        "type": raw.get("type", 0),
        "author": _some(id=_text(author.get("id")), name=_person(author), bot=bool(author.get("bot")),
                        webhook=bool(raw.get("webhook_id"))),
        **_words(raw),
        **_some(
            edited=raw.get("edited_timestamp"), flags=raw.get("flags"), sent=sent,
            people={str(user["id"]): _person(user) for user in raw.get("mentions") or ()},
            roles=[str(role) for role in raw.get("mention_roles") or ()],
            channels={str(c["id"]): _text(c.get("name")) for c in raw.get("mention_channels") or ()} | named,
            buttons=_buttons(raw), stickers=[_text(s.get("name")) for s in raw.get("sticker_items") or ()],
            reply=_some(kind=reply.get("type"), message=reply.get("message_id"), channel=reply.get("channel_id")),
            passed_on=[_words(s.get("message") or {}) for s in raw.get("message_snapshots") or ()],
        ),
    }
    return json.dumps(filtered(form), ensure_ascii=False, separators=(",", ":"))


# --- And back ---


def _attachment(form: Mapping[str, Any]) -> Any:
    return SimpleNamespace(filename=form.get("name", ""), size=form.get("size", 0),
                           width=form.get("width"), height=form.get("height"))


def _embed(form: Mapping[str, Any]) -> Any:
    image = form.get("image")
    return SimpleNamespace(
        type=form["type"], title=form.get("title"), description=form.get("text"),
        fields=[SimpleNamespace(name=f["name"], value=f["value"], inline=f.get("inline", False)) for f in form.get("fields", ())],
        author=SimpleNamespace(name=form.get("author")),
        color=SimpleNamespace(value=form["color"]) if "color" in form else None,
        # Only that there is one. The picture itself comes from Discord.
        image=SimpleNamespace(url="kept", width=image.get("width"), height=image.get("height")) if image else None)


def message(kept: Stored) -> Any:
    """What ``older.read`` takes. Of a purged one only its id is left."""
    form = kept.body
    if kept.purged:
        return SimpleNamespace(id=kept.id, sent=None)
    return SimpleNamespace(
        id=kept.id, type=discord.enums.try_enum(discord.MessageType, form["type"]),
        author=SimpleNamespace(id=int(form["author"].get("id") or 0)),
        content=form.get("text", ""), lengths=tuple(form.get("lengths") or ()) or None,
        created_at=discord.utils.snowflake_time(kept.id),
        attachments=[_attachment(f) for f in form.get("files", ())],
        embeds=[_embed(c) for c in form.get("cards", ())],
        components=[SimpleNamespace(children=[SimpleNamespace(custom_id=item.get("id")) for item in row])
                    for row in form.get("buttons", ())],
        sent=form.get("sent"))


def as_discord(raws: Iterable[Mapping[str, Any]], thread_id: int) -> list[discord.Message]:
    """discord.py's own objects out of Discord's JSON, to compare the two roads. The
    client is never logged in, so they can't ask or change anything. By one private
    name of its."""
    client = discord.Client(intents=discord.Intents.none())
    channel = client.get_partial_messageable(thread_id)
    return [discord.Message(state=client._connection, channel=channel, data=raw) for raw in raws]
