"""One UI timer per logical request, measuring only gateway round trips."""
from contextvars import ContextVar
from itertools import count
import time
from urllib.error import HTTPError


class RequestTime:
    _ids = count(1)

    def __init__(self, label="在线规划", *, budget_s=None):
        self.trace = next(self._ids)
        self.budget_s = budget_s
        self.created = time.monotonic()
        self.label = label
        self.state = (None,None)

    def text(self):
        total,start = self.state
        if total is None:
            return ""
        seconds = total + (max(0,time.monotonic()-start) if start is not None else 0)
        return f"{self.label} {seconds:.1f}秒"

    def run(self, fn, *args):
        token = _active.set(self)
        try:
            return fn(*args)
        finally:
            _active.reset(token)


_active = ContextVar("theater_gateway_timer",default=None)


def active_trace():
    timer = _active.get()
    return {"trace": timer.trace} if timer is not None else {}


def check_current():
    timer = _active.get()
    valid = getattr(timer, "is_current", None)
    if valid is not None and not valid():
        raise InterruptedError("已停止过期的手法请求")


def fast_requests(analyst):
    if not callable(getattr(type(analyst), "_stream_request", None)):
        return False
    enabled = getattr(analyst, "fast_requests_enabled", None)
    return enabled() if callable(enabled) else True


def routes(analyst):
    config = getattr(analyst, "planning_routes", None)
    return config if isinstance(config, dict) else {}


def route_model(analyst, stage):
    """Only choose the model on the configured gateway, never mutate a shared client."""
    return routes(analyst).get(stage) or getattr(analyst, "model", None)


def split_team(analyst):
    return (routes(analyst).get("split") is True
            or route_model(analyst, "team") != route_model(analyst, "rotation"))


def compact_request(analyst, content, timeout, max_tokens, metrics=None, *, allow_preview=False,
                    stage="choice"):
    """Negotiate once per gateway/model. Do not duplicate stalled requests."""
    model = route_model(analyst, stage)
    scope = (analyst.base_url, model)
    stream = getattr(analyst, "_no_stream_for", None) != scope
    body = dict(model=model, messages=[dict(role="user", content=content)],
                max_tokens=max_tokens, stream=stream)
    thinking_off = routes(analyst).get("thinking_off") is True
    progressive = stage in ("team", "rotation") and split_team(analyst)
    if thinking_off:
        body["thinking"] = {"type": "disabled"}
    deepseek = "deepseek" in str(model).lower() and thinking_off
    if deepseek:
        body["reasoning_effort"] = "none"
        # Some auto routers use a separate boolean at the routing layer.
        # Don't send this extension to a native endpoint or a rejecting route.
        if ((progressive or stage=="choice") and str(model).lower().startswith("auto/")
                and getattr(analyst, "_no_thinking_flag_for", None) != scope):
            body["enable_thinking"] = False
    if routes(analyst).get(stage) or deepseek:
        body.update(temperature=0.1, response_format={"type":"json_object"})
    start = time.monotonic()
    def receive(text):
        if metrics is not None and "first_text_ms" not in metrics and text and text.strip():
            metrics.setdefault("first_text_ms", round((time.monotonic()-start)*1000))
        timer = _active.get()
        preview = getattr(timer,"on_content",None)
        if allow_preview and preview:
            preview(text)
    if metrics is not None:
        metrics.update(request_mode="compact_stream" if stream else "compact_json",
                       request_chars=len(content))
    # Negotiate each optional capability at most once. Never resubmit a
    # timeout, an interrupted response or a rate-limited request.
    no_flag = False
    retried_empty = False
    seconds = timeout
    while True:
        try:
            answer = timed_request(analyst, body, seconds, stream=stream, receive=receive,
                                   progressive=progressive)
        except ValueError as exc:
            left = timeout - (time.monotonic()-start)
            timer = _active.get()
            review = stage=="rotation" and getattr(timer,"label",None)=="战斗复盘"
            if ((stage != "choice" and not review) or retried_empty or not stream or left < 1
                    or getattr(exc,"code",None) != "reasoning_only"):
                raise
            # A completed stream with no visible tokens is not a pick. Retry
            # once, within the same deadline, without disabling future SSE.
            retried_empty = True
            seconds = left
            body = dict(body, max_tokens=max(1536, max_tokens*2))
            if metrics is not None:
                metrics["reasoning_retry"] = True
            continue
        except HTTPError as exc:
            left = timeout - (time.monotonic()-start)
            if left < 1 or exc.code not in (400, 405, 415, 422):
                raise
            if "enable_thinking" in body and exc.code in (400, 422):
                body = body.copy()
                del body["enable_thinking"]
                seconds, no_flag = left, True
                continue
            if not stream:
                raise
            if metrics is not None:
                metrics.update(request_mode="compact_json", stream_rejected=exc.code)
            stream, seconds = False, min(6, left)
            body = dict(body, stream=False)
            continue
        if no_flag:
            analyst._no_thinking_flag_for = scope
        if not stream:
            analyst._no_stream_for = scope
        return answer


def timed_request(analyst, body, timeout, *, stream=False, receive=None, progressive=False):
    timer = _active.get()
    def send():
        check_current()
        if stream:
            if progressive and timer and callable(getattr(type(analyst), "_stream_planning", None)):
                # Share the stage deadline with one validation repair. A 6s
                # hard cutoff can expire before this gateway's first SSE event.
                remaining = min(60, analyst.total_budget_s, getattr(timer,"budget_s",None) or 60) - elapsed
                if remaining < 1:
                    raise TimeoutError("本阶段的在线规划时间已用完")
                return analyst._stream_planning(body, timeout=min(remaining, max(12, timeout)),
                                                progress_budget=remaining,
                                                on_content=receive or (lambda _: None))
            return analyst._stream_request(body, timeout=timeout, on_content=receive or (lambda _: None))
        return analyst._request(body,timeout=timeout)
    if timer is None:
        return send()
    elapsed = timer.state[0] or 0.
    budget = getattr(timer, "budget_s", None)
    if budget is not None:
        remaining = budget - elapsed
        if remaining <= 0:
            raise TimeoutError("本阶段的在线规划时间已用完")
        timeout = min(timeout, remaining)
    start = time.monotonic()
    timer.state = elapsed,start
    try:
        return send()
    finally:
        timer.state = elapsed+time.monotonic()-start,None
