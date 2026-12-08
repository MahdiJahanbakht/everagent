# =============================================================================
# Nabat Mattermost scope guard
# =============================================================================
# This file is appended to Hermes' Mattermost adapter
# (plugins/platforms/mattermost/adapter.py) at image build time by the Dockerfile.
# It enforces the agent scoping rules at the adapter level:
#
#   * inbound  — only channels of MM_TEAM_NAME the bot is a member of are
#                processed; anything else is dropped WITH an INFO log line
#                (no more silent drops) and never reaches the agent.
#   * commands — "<bot> add @user" / "<bot> remove @user" from a member of
#                MM_ADMIN_USERS updates MATTERMOST_ALLOWED_USERS at runtime,
#                so the DM/sender allowlist no longer needs a restart.
#   * outbound — posts are blocked outside the allowed channels; DM targets
#                are allowed only when the other member is allowlisted.
#
# The scope state is written by entrypoint.sh at startup (channels, base
# members, persisted added/removed deltas) and kept in sync here. It lives at
# NABAT_SCOPE_STATE_PATH (a mounted volume) so runtime allowlist deltas survive
# full container recreation, not just restarts.
# =============================================================================

_NABAT_CMD_RE = re.compile(
    r"^\s*(add|remove|allow|deny)\s+(.+?)\s*$", re.IGNORECASE
)
_NABAT_HANDLED_POSTS = set()
_NABAT_CHANNEL_INFO = {}


def _nabat_allowed_channels():
    raw = os.getenv("MATTERMOST_ALLOWED_CHANNELS", "")
    return {c.strip() for c in raw.split(",") if c.strip()}


def _nabat_allowed_users():
    raw = os.getenv("MATTERMOST_ALLOWED_USERS", "")
    return {u.strip() for u in raw.split(",") if u.strip()}


def _nabat_admins():
    raw = os.getenv("MM_ADMIN_USERS", "")
    return {a.strip().lstrip("@").lower() for a in raw.split(",") if a.strip()}


def _nabat_state_path():
    explicit = (os.getenv("NABAT_SCOPE_STATE_PATH") or "").strip()
    if explicit:
        return Path(explicit)
    home = os.getenv("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home) / "mattermost_scope.json"


def _nabat_load_state():
    legacy = Path(os.getenv("HERMES_HOME") or str(Path.home() / ".hermes")) / "mattermost_scope.json"
    for path in (_nabat_state_path(), legacy):
        try:
            return json.loads(path.read_text())
        except Exception:
            continue
    return {}


def _nabat_save_state(state):
    try:
        path = _nabat_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
        tmp.replace(path)
    except Exception as exc:  # pragma: no cover - best effort persistence
        logger.warning("Mattermost scope: could not persist state: %s", exc)


def _nabat_sync_users_env(state):
    """Recompute MATTERMOST_ALLOWED_USERS from persisted state (in-process)."""
    members = set(state.get("members") or [])
    added = set(state.get("added") or [])
    removed = set(state.get("removed") or [])
    effective = sorted((members | added) - removed)
    os.environ["MATTERMOST_ALLOWED_USERS"] = ",".join(effective)
    return effective


async def _nabat_channel_info(adapter, channel_id):
    """Channel name/type, cached, for readable audit logs."""
    if channel_id in _NABAT_CHANNEL_INFO:
        return _NABAT_CHANNEL_INFO[channel_id]
    data = await adapter._api_get(f"channels/{channel_id}") or {}
    if not isinstance(data, dict):
        data = {}
    info = {"name": data.get("name") or channel_id, "type": data.get("type") or ""}
    _NABAT_CHANNEL_INFO[channel_id] = info
    return info


async def _nabat_reply(adapter, channel_id, text):
    """Post an acknowledgement using the unguarded API helper (channel is in scope)."""
    await _NABAT_ORIG_API_POST(
        adapter, "posts", {"channel_id": channel_id, "message": text}
    )


def _nabat_mentions_bot(adapter, message):
    targets = {
        t.lower()
        for t in (f"@{adapter._bot_username}", f"@{adapter._bot_user_id}")
        if t.strip("@")
    }
    if not targets:
        return False
    stripped = message.lstrip()
    return any(stripped.lower().startswith(t) for t in targets)


async def _nabat_handle_command(adapter, post, sender_name):
    """Handle allowlist admin commands. Returns True when the message was consumed."""
    message = post.get("message") or ""
    if not _nabat_mentions_bot(adapter, message):
        return False

    # Drop the leading mention(s) so "@bot add @user" parses as "add @user".
    body = re.sub(r"^(\s*@\S+\s+)+", "", message).strip()
    match = _NABAT_CMD_RE.match(body)
    if not match:
        return False

    post_id = post.get("id") or ""
    if post_id:
        if post_id in _NABAT_HANDLED_POSTS:
            return True
        if len(_NABAT_HANDLED_POSTS) > 1000:
            _NABAT_HANDLED_POSTS.clear()
        _NABAT_HANDLED_POSTS.add(post_id)

    channel_id = post.get("channel_id") or ""
    if (sender_name or "").lstrip("@").lower() not in _nabat_admins():
        await _nabat_reply(
            adapter,
            channel_id,
            "⛔ فقط ادمین‌های Mattermost (MM_ADMIN_USERS) می‌توانند فهرست مجاز را تغییر دهند.",
        )
        return True

    action = match.group(1).lower()
    names = [
        n.lstrip("@").strip()
        for n in re.split(r"[\s,]+", match.group(2))
        if n.lstrip("@").strip()
    ]
    if not names:
        return False

    add = action in ("add", "allow")
    state = _nabat_load_state()
    if not state.get("members"):
        # State file missing (e.g. written by an older build): seed the base
        # membership from the current allowlist so we only apply deltas.
        state["members"] = sorted(_nabat_allowed_users())
    members = set(state.get("members") or [])
    added = set(state.get("added") or [])
    removed = set(state.get("removed") or [])
    effective_before = (members | added) - removed

    changed, unchanged, unknown = [], [], []
    for name in names:
        from urllib.parse import quote

        data = await adapter._api_get(f"users/username/{quote(name)}") or {}
        user_id = data.get("id") if isinstance(data, dict) else None
        if not user_id:
            unknown.append(name)
            continue
        if add:
            removed.discard(user_id)
            if user_id in effective_before:
                unchanged.append(name)
            else:
                added.add(user_id)
                changed.append(name)
        else:
            added.discard(user_id)
            if user_id in effective_before:
                removed.add(user_id)
                changed.append(name)
            else:
                unchanged.append(name)

    state["added"] = sorted(added)
    state["removed"] = sorted(removed)
    _nabat_save_state(state)
    effective = _nabat_sync_users_env(state)

    parts = []
    verb = "added" if add else "removed"
    label = "افزوده شد" if add else "حذف شد"
    if changed:
        parts.append(f"✅ {label}: " + ", ".join(f"@{n}" for n in changed))
    if unchanged:
        parts.append(f"ℹ️ از قبل {('مجاز' if add else 'غیرمجاز')}: " + ", ".join(f"@{n}" for n in unchanged))
    if unknown:
        parts.append(f"⚠️ کاربر ناشناخته: " + ", ".join(f"@{n}" for n in unknown))
    parts.append(f"فهرست مجاز مؤثر: {len(effective)} کاربر.")

    logger.info(
        "Mattermost scope: @%s %s %s (effective allowlist=%d)",
        (sender_name or "?").lstrip("@"),
        verb,
        ", ".join(changed or unchanged or unknown),
        len(effective),
    )
    await _nabat_reply(adapter, channel_id, "\n".join(parts))
    return True


# ---------------------------------------------------------------------------
# Outbound scope
# ---------------------------------------------------------------------------
async def _nabat_outbound_allowed(adapter, channel_id):
    if not channel_id:
        return False, "missing channel id"
    if channel_id in _nabat_allowed_channels():
        return True, ""
    info = await _nabat_channel_info(adapter, channel_id)
    if info.get("type") == "D":
        members = await adapter._api_get(f"channels/{channel_id}/members") or []
        peers = {
            m.get("user_id")
            for m in (members if isinstance(members, list) else [])
            if isinstance(m, dict) and m.get("user_id")
        }
        if peers & _nabat_allowed_users():
            return True, ""
        return False, "DM peer is not in the allowlist"
    return False, f"channel '{info.get('name')}' is outside MM_TEAM_NAME scope"


# ---------------------------------------------------------------------------
# Install the guards
# ---------------------------------------------------------------------------
_NABAT_ORIG_API_POST = MattermostAdapter._api_post


async def _nabat_guarded_api_post(self, path, payload, *args, **kwargs):
    if str(path).strip("/") == "posts" and isinstance(payload, dict):
        ok, reason = await _nabat_outbound_allowed(self, payload.get("channel_id") or "")
        if not ok:
            logger.warning(
                "Mattermost scope: BLOCKED outbound post -> %s (%s)",
                payload.get("channel_id"),
                reason,
            )
            return {}
    return await _NABAT_ORIG_API_POST(self, path, payload, *args, **kwargs)


_NABAT_ORIG_WS_EVENT = MattermostAdapter._handle_ws_event


async def _nabat_guarded_ws_event(self, event):
    try:
        if isinstance(event, dict) and event.get("event") == "posted":
            data = event.get("data") or {}
            raw_post = data.get("post")
            post = json.loads(raw_post) if raw_post else None
            if (
                isinstance(post, dict)
                and post.get("user_id")
                and post.get("user_id") != self._bot_user_id
                and not post.get("type")
            ):
                channel_type = data.get("channel_type", "O")
                channel_id = post.get("channel_id", "")
                sender = (data.get("sender_name") or "").lstrip("@")
                if channel_type != "D":
                    if channel_id not in _nabat_allowed_channels():
                        info = await _nabat_channel_info(self, channel_id)
                        logger.info(
                            "Mattermost scope: ignored message in non-allowed channel "
                            "'%s' (%s) from @%s post=%s",
                            info.get("name"),
                            channel_id,
                            sender or post.get("user_id"),
                            post.get("id"),
                        )
                        return
                    if await _nabat_handle_command(self, post, sender):
                        return
    except Exception as exc:  # never break inbound handling because of the guard
        logger.warning("Mattermost scope: inbound guard error: %s", exc)
    return await _NABAT_ORIG_WS_EVENT(self, event)


MattermostAdapter._api_post = _nabat_guarded_api_post
MattermostAdapter._handle_ws_event = _nabat_guarded_ws_event


# Out-of-process senders (cron / `hermes send`) bypass the adapter instance.
_NABAT_ORIG_STANDALONE_SEND = _standalone_send


async def _nabat_standalone_target_allowed(pconfig, channel_id):
    if channel_id in _nabat_allowed_channels():
        return True
    import aiohttp

    base_url = (
        (getattr(pconfig, "extra", {}) or {}).get("url")
        or os.getenv("MATTERMOST_URL", "")
    ).rstrip("/")
    token = (
        getattr(pconfig, "token", None) or os.getenv("MATTERMOST_TOKEN", "")
    ).strip()
    if not base_url or not token:
        return False
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10)
        ) as session:
            async with session.get(
                f"{base_url}/api/v4/channels/{channel_id}", headers=headers
            ) as resp:
                if resp.status >= 400:
                    return False
                info = await resp.json()
            if info.get("type") != "D":
                return False
            async with session.get(
                f"{base_url}/api/v4/channels/{channel_id}/members", headers=headers
            ) as resp:
                if resp.status >= 400:
                    return False
                members = await resp.json()
        peers = {
            m.get("user_id") for m in members if isinstance(m, dict) and m.get("user_id")
        }
        return bool(peers & _nabat_allowed_users())
    except Exception:
        return False


async def _nabat_guarded_standalone_send(pconfig, chat_id, message, **kwargs):
    if not await _nabat_standalone_target_allowed(pconfig, chat_id):
        logger.warning(
            "Mattermost scope: BLOCKED standalone send -> %s (outside MM_TEAM_NAME scope)",
            chat_id,
        )
        return {"error": "Target channel is outside the MM_TEAM_NAME scope"}
    return await _NABAT_ORIG_STANDALONE_SEND(pconfig, chat_id, message, **kwargs)


_standalone_send = _nabat_guarded_standalone_send
