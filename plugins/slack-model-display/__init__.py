"""Opt-in final-answer Slack names. No profile changes or additional API calls."""
from collections import deque
from contextvars import ContextVar
import re
import sys
import threading
import time
from typing import Any

_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,159}\Z")
_MAX_TRACKED = 64
_PENDING_TTL = 300.0

# Bind before gateway executor / bounded hook workers copy the context. Mutate
# the envelope, not the worker ContextVar; never cache a process-wide last model.
_turn: ContextVar[Any] = ContextVar('slack_model_display_turn', default=None)
_delivery: ContextVar[Any] = ContextVar('slack_model_display_delivery', default=None)
_name: ContextVar[Any] = ContextVar('slack_model_display_name', default=None)

# Cross-task bridge for durable FIFO drain tasks (Hermes >= 0.23.6): LLM hooks
# execute in a separate drain task where pre_gateway_dispatch is skipped, while
# adapter.send runs in the ingress waiter task (or settled-delivery task).
_lock = threading.Lock()
_active: dict[str, dict[str, Any]] = {}
_pending: deque[dict[str, Any]] = deque()


async def _on_dispatch(event=None, **kwargs):
    source: Any = getattr(event, 'source', None)
    platform = getattr(getattr(source, 'platform', None), 'value', '')
    _turn.set({'chat_id': source.chat_id, 'scope_id': getattr(source, 'scope_id', None),
               'thread_id': getattr(source, 'thread_id', None),
               'message_id': getattr(event, 'message_id', None) or getattr(source, 'message_id', None),
               'response': None, 'final': None}
              if platform == 'slack' else None)


def _is_child():
    try:
        from agent.delegation_context import is_delegated_child_context
        return is_delegated_child_context()
    except ImportError:
        return True  # Without a child guard, attribution cannot be proven safe.


def _bound_slack_turn():
    sc = sys.modules.get('gateway.session_context')
    if sc is None:
        return None
    bound = getattr(sc, 'bound_session_env', None)
    if not callable(bound) or bound('HERMES_SESSION_PLATFORM') != 'slack':
        return None
    chat_id = bound('HERMES_SESSION_CHAT_ID')
    if not chat_id:
        return None
    turn_ev_var = getattr(sc, '_SESSION_TURN_EVENT', None)
    event = turn_ev_var.get() if turn_ev_var is not None else None
    source = getattr(event, 'source', None)
    return {
        'chat_id': chat_id,
        'scope_id': bound('HERMES_SESSION_SCOPE_ID') or getattr(source, 'scope_id', None) or None,
        'thread_id': bound('HERMES_SESSION_THREAD_ID') or getattr(source, 'thread_id', None) or None,
        'message_id': (getattr(event, 'message_id', None)
                       or bound('HERMES_SESSION_MESSAGE_ID')
                       or getattr(source, 'message_id', None) or None),
        'response': None,
        'final': None,
    }


def _prune_pending(now: float) -> None:
    while _pending and not _pending[0].get('in_flight') and _pending[0].get('expires_at', 0.0) <= now:
        _pending.popleft()


def _variants(text: str) -> frozenset[str]:
    # Reuse the running gateway's exact sanitizer (redaction / terminal EOS),
    # never fuzzy-match or import its process entry point from a hook worker.
    variants = {text}
    sanitize = getattr(sys.modules.get('gateway.run'), '_sanitize_gateway_final_response', None)
    if callable(sanitize):
        clean = sanitize('slack', text)
        if isinstance(clean, str) and clean.strip():
            variants.add(clean.strip())
    return frozenset(variants)


def _on_request(session_id='', platform='', turn_id='', **kwargs):
    if platform != 'slack' or not session_id or _is_child():
        return
    turn = _turn.get()
    if turn is not None:
        turn.update(response=None, final=None, session_id=session_id, turn_id=turn_id)
        return
    bound = _bound_slack_turn()
    if bound is None:
        return
    bound.update(session_id=session_id, turn_id=turn_id)
    with _lock:
        _active.pop(session_id, None)
        _active[session_id] = bound
        while len(_active) > _MAX_TRACKED:
            del _active[next(iter(_active))]


def _on_response(session_id='', platform='', response_model=None, assistant_message=None,
                 turn_id='', **kwargs):
    if platform != 'slack' or not session_id or _is_child():
        return
    content = getattr(assistant_message, 'content', None)
    content = content.strip() if isinstance(content, str) else None
    if getattr(assistant_message, 'tool_calls', None):
        response_model = None
    turn = _turn.get()
    if turn is not None:
        if turn.get('session_id', session_id) != session_id or turn.get('turn_id', turn_id) != turn_id:
            return
        turn['response'] = (session_id, content, response_model)
        return
    with _lock:
        turn = _active.get(session_id)
        if (turn is None or turn.get('session_id', session_id) != session_id
                or turn.get('turn_id', turn_id) != turn_id):
            return
        turn['response'] = (session_id, content, response_model)


def _on_final(session_id='', platform='', assistant_response=None, turn_id='', **kwargs):
    if platform != 'slack' or not session_id or _is_child():
        return
    if not isinstance(assistant_response, str) or not assistant_response.strip():
        return
    text = assistant_response.strip()
    variants = _variants(text)
    turn = _turn.get()
    if turn is not None:
        if turn.get('session_id') != session_id or turn.get('turn_id', '') != turn_id:
            return
        response = turn.get('response')
        model = response[2] if response and response[1] == text else None
        turn['final'] = (variants, model)
        return
    with _lock:
        turn = _active.get(session_id)
        if turn is None or turn.get('session_id') != session_id or turn.get('turn_id', '') != turn_id:
            return
        _active.pop(session_id, None)
        response = turn.get('response')
        model = response[2] if response and response[1] == text else None
        turn['final'] = (variants, model)
        turn['response'] = None
        now = time.monotonic()
        turn['expires_at'] = now + _PENDING_TTL
        turn['in_flight'] = False
        _prune_pending(now)
        _pending.append(turn)
        while len(_pending) > _MAX_TRACKED:
            _pending.popleft()


def _slack_factory(app, adapter, base_name=''):
    original: Any = getattr(adapter, '_post_chunks', None)
    call: Any = getattr(adapter, '_call_with_block_fallback', None)
    send: Any = getattr(adapter, 'send', None)
    if (not all(callable(f) for f in (original, call, send))
            or getattr(original, '_model_display_wrapped', False)):
        return

    def _route_matches(turn, chat_id, text, reply_to, metadata):
        final = turn.get('final')
        if not final or turn['chat_id'] != chat_id or text not in final[0]:
            return False
        if turn.get('scope_id'):
            resolve_team = getattr(adapter, '_metadata_team_id', None)
            if not (callable(resolve_team) and resolve_team(metadata) == turn['scope_id']):
                return False
        if turn.get('thread_id'):
            resolve_thread = getattr(adapter, '_resolve_thread_ts', None)
            # A synthetic ingress thread becomes a flat outbound reply when
            # reply_in_thread=false. Compare routes using the adapter's semantics,
            # but also require the raw identity: unrelated synthetic threads can
            # both resolve to None and must never share attribution.
            md = metadata or {}
            raw_thread = md.get('thread_id') or md.get('thread_ts') or reply_to
            if not (callable(resolve_thread) and raw_thread == turn['thread_id']
                    and resolve_thread(reply_to, metadata) == resolve_thread(
                        turn['message_id'], {'thread_id': turn['thread_id']})):
                return False
        return True

    def _local_matches(local_turn, entry):
        if entry['chat_id'] != local_turn['chat_id']:
            return False
        if (local_turn.get('scope_id') or None) != (entry.get('scope_id') or None):
            return False
        if (local_turn.get('thread_id') or None) != (entry.get('thread_id') or None):
            return False
        if (local_turn.get('message_id') and entry.get('message_id')
                and local_turn['message_id'] != entry['message_id']):
            return False
        return True

    def _recovered_message_matches(entry, reply_to, metadata):
        entry_msg = entry.get('message_id')
        if not entry_msg:
            return False
        md_msg = (metadata or {}).get('message_id')
        if md_msg is not None:
            return md_msg == entry_msg
        return reply_to == entry_msg

    async def post(chat_id, team_id, content, formatted, thread_ts):
        final = _delivery.get()
        name = None
        if final:
            model = final[1] if isinstance(final[1], str) and _MODEL.fullmatch(final[1]) else '모델 확인 불가'
            base = (base_name or getattr(adapter, '_team_bot_names', {}).get(team_id)
                    or getattr(adapter, '_bot_display_name', None) or 'Hermes')
            name = f'{base} ({model})'
        token = _name.set(name)
        try:
            return await original(chat_id, team_id, content, formatted, thread_ts)
        finally:
            _name.reset(token)

    async def decorate(client_fn, method, kwargs, verb):
        name = _name.get()
        if method == 'chat_postMessage' and name:
            kwargs = {**kwargs, 'username': name}
        return await call(client_fn, method, kwargs, verb)

    async def deliver(chat_id, content, reply_to=None, metadata=None):
        text = content.strip() if isinstance(content, str) else ''
        # notify alone also marks command replies. Require the finalized turn's
        # exact text as well, and never let reasoning/commentary consume it.
        can_deliver = bool(
            text and metadata and metadata.get('notify') is True
            and not metadata.get('_interim_send') and not metadata.get('expect_edits')
        )
        local_turn = _turn.get()
        matched_local = None
        matched_pending = None
        final = None
        if can_deliver:
            if local_turn is not None and local_turn.get('final') is not None:
                if _route_matches(local_turn, chat_id, text, reply_to, metadata):
                    matched_local = local_turn
                    final = local_turn['final']
            else:
                with _lock:
                    _prune_pending(time.monotonic())
                    for entry in _pending:
                        if entry.get('in_flight'):
                            continue
                        if local_turn is not None:
                            if not _local_matches(local_turn, entry):
                                continue
                        elif not _recovered_message_matches(entry, reply_to, metadata):
                            continue
                        if _route_matches(entry, chat_id, text, reply_to, metadata):
                            entry['in_flight'] = True
                            matched_pending = entry
                            final = entry['final']
                            break
        token = _delivery.set(final)
        succeeded = False
        try:
            result = await send(chat_id, content, reply_to=reply_to, metadata=metadata)
            succeeded = bool(getattr(result, 'success', False))
            # Streams/ephemerals bypass _post_chunks. Successful delivery consumes
            # evidence there too; failed sends retain it for the existing retry.
            if matched_local is not None and succeeded and matched_local.get('final') is final:
                matched_local['final'] = None
                matched_local['response'] = None
            return result
        finally:
            _delivery.reset(token)
            if matched_pending is not None:
                with _lock:
                    if succeeded:
                        for idx, entry in enumerate(_pending):
                            if entry is matched_pending:
                                del _pending[idx]
                                break
                    else:
                        matched_pending['in_flight'] = False

    adapter.send = deliver
    post._model_display_wrapped = True
    adapter._post_chunks = post
    adapter._call_with_block_fallback = decorate


def register(ctx):
    ctx.register_hook('pre_gateway_dispatch', _on_dispatch)
    ctx.register_hook('pre_api_request', _on_request)
    ctx.register_hook('post_api_request', _on_response)
    ctx.register_hook('post_llm_call', _on_final)
    base_name = ctx.get_config('base_name', '')
    ctx.register_platform_handler('slack', lambda app, adapter: _slack_factory(app, adapter, base_name))
