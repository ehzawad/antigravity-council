"""Antigravity NDJSON, deliberately not the Codex or Claude SDK wire protocol."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any

from council_common import CouncilError, strict_json
from council_policy import FULL_PERMISSION_MODE, INFRA_TOOLS, TOOLS, profile_name

MAX_EVENT_BYTES = 32 * 1024 * 1024


def shortfall(result: dict) -> str:
    """Why a terminal result is not a complete answer; empty when it is."""
    if result.get("status") != "SUCCESS":
        return str(result.get("error") or f"terminal status {result.get('status')}")
    if result.get("error"):
        return str(result["error"])
    if result.get("finished_reason"):
        # A turn cut by --print-timeout still says SUCCESS and exits 0 (observed on 1.6.6).
        return f"turn ended early ({result['finished_reason']}); the response is partial"
    text = result.get("response")
    return "" if isinstance(text, str) and text.strip() else "empty terminal response"


# Observed openings: "Waiting for the two audit subagents ...", "Received the report from
# X; waiting for Y ...", "I have launched an adversarial review ...". Anything else stays.
CHATTER = re.compile(r"(?:still )?waiting\b|(?:received\b|both\b)[^\n]*\bwaiting for\b|(?:i have|i've) (?:launched|started)\b", re.I | re.S)


def without_chatter(response: str, messages: list[str]) -> str:
    """Drop the progress notes that precede a report.

    agy joins every message of a turn into the response. Only short leading messages that
    read as waiting notes go, and only while another message follows; the raw log keeps all.
    """
    if "".join(messages).strip() != response.strip():
        return response
    while len(messages) > 1 and len(messages[0]) < 300 and CHATTER.match(messages[0].strip()):
        messages = messages[1:]
    return "".join(messages).strip()


@dataclass
class Stream:
    role: dict
    pending: bytearray = field(default_factory=bytearray)
    init: dict | None = None
    result: dict | None = None  # the latest terminal result
    results: list[dict] = field(default_factory=list)
    # One terminal result is allowed per submitted prompt. The runner raises this
    # before it sends a full role's self-verification turn on the same stream.
    prompts_sent: int = 1
    inputs_since_result: int = 0
    messages: dict = field(default_factory=dict)  # this turn's agent messages by step
    conversation_id: str | None = None
    unsafe_to_replay: bool = False
    ran_command: bool = False
    tool_errors: list[str] = field(default_factory=list)
    audit_warnings: list[str] = field(default_factory=list)
    events: int = 0

    def feed(self, data: bytes) -> None:
        self.pending.extend(data)
        while True:
            cut = self.pending.find(b"\n")
            if cut < 0:
                if len(self.pending) > MAX_EVENT_BYTES:
                    raise CouncilError("one NDJSON event exceeds 32 MiB; output was not truncated into success")
                break
            if cut > MAX_EVENT_BYTES:
                raise CouncilError("one NDJSON event exceeds 32 MiB")
            line = bytes(self.pending[:cut])
            del self.pending[:cut + 1]
            self.line(line)

    def finish(self) -> None:
        if self.pending.strip():
            self.line(bytes(self.pending))
        self.pending.clear()

    def line(self, line: bytes) -> None:
        if not line.strip():
            return
        try:
            event = strict_json(line.decode("utf-8"))
        except (CouncilError, UnicodeError) as exc:
            self.unsafe_to_replay = True
            raise CouncilError(f"malformed Antigravity stdout event: {exc}") from exc
        if not isinstance(event, dict) or not isinstance(event.get("event"), str):
            self.unsafe_to_replay = True
            raise CouncilError("expected Antigravity event key, not Codex/Claude type messages")
        self.events += 1
        kind = event["event"]
        if kind == "init":
            if self.init is not None or self.result is not None:
                raise CouncilError("duplicate or out-of-order init")
            init = event.get("init")
            if not isinstance(init, dict):
                raise CouncilError("init payload missing")
            self.init = init
            self.conversation_id = event.get("conversation_id")
            # init.model is reported only when overridden, so a role that
            # inherits agy's default has nothing to compare against.
            if "model" in self.role and init.get("model") != self.role["model"]:
                raise CouncilError(f"init model {init.get('model')!r} differs from pin {self.role['model']!r}")
            expected_agent = profile_name(self.role["access"])
            if init.get("agent") != expected_agent:
                raise CouncilError(f"init agent {init.get('agent')!r} differs from trusted profile {expected_agent!r}")
            tools = init.get("tools")
            if not isinstance(tools, list) or not tools or not all(isinstance(t, str) for t in tools):
                raise CouncilError("init.tools missing or invalid; cannot audit capability boundary")
            # Real agy reports its whole tool registry in init.tools, before the
            # profile's tool list is applied, so a superset is expected here. The
            # profile restriction itself is enforced by the CLI executor and
            # observed per tool step below. agy also refuses to build an agent whose
            # profile names a tool it lacks, so a name missing here is a relabelling:
            # record it, never fail the role (1.6.6 relabelled three, which stopped every role).
            missing = TOOLS[self.role["access"]] - set(tools)
            if missing:
                self.audit_warnings.append("profile tools this agy does not list: " + ", ".join(sorted(missing)))
            # Documented: permission_mode is always-proceed under --dangerously-skip-permissions.
            # Anything else means full access did not take effect (e.g. an admin policy).
            if self.role["access"] == "full" and init.get("permission_mode") != FULL_PERMISSION_MODE:
                raise CouncilError(f"full access requested but init.permission_mode is "
                                   f"{init.get('permission_mode')!r}, not {FULL_PERMISSION_MODE!r}")
        elif kind == "step_update":
            if self.init is None or len(self.results) >= self.prompts_sent:
                raise CouncilError("step_update outside an active turn")
            step = event.get("step_update")
            if not isinstance(step, dict):
                self.unsafe_to_replay = True
                raise CouncilError("invalid step_update payload")
            st = step.get("step_type")
            if self.results and not self.inputs_since_result and st != "user_input":
                raise CouncilError("step_update before the next turn's user_input")
            if st == "user_input":
                self.inputs_since_result += 1
            if st == "agent_response" and isinstance(step.get("text_delta"), str):
                key = step.get("step_index")
                self.messages[key] = self.messages.get(key, "") + step["text_delta"]
            if st not in {"user_input", "agent_response", "checkpoint", "unknown"}:
                self.unsafe_to_replay = True
            if st == "tool":
                name = step.get("tool_name")
                self.ran_command = self.ran_command or name == "run_command"
                if name not in TOOLS[self.role["access"]] | INFRA_TOOLS:
                    if self.role["access"] != "full" or not isinstance(name, str) or not name:
                        raise CouncilError(f"worker attempted tool outside profile: {name!r}")
                    # Full roles have no capability boundary to defend: the CLI enforces
                    # the profile, and a renamed or auxiliary step name must not discard
                    # the role's work. Record it once as evidence instead.
                    note = f"tool step outside the full profile list (recorded, not fatal): {name}"
                    if note not in self.audit_warnings:
                        self.audit_warnings.append(note)
                info = step.get("tool_info")
                if isinstance(info, dict) and info.get("error"):
                    self.tool_errors.append(json.dumps(info["error"], ensure_ascii=True))
            if step.get("subagent_info"):
                self.unsafe_to_replay = True
                if self.role["access"] != "full":
                    raise CouncilError("nested subagents are not authorized in this worker profile")
                # Full workers may use agy's own subagents; their work is evidence too.
                note = "worker used agy subagents; their work is part of this reply's evidence"
                if note not in self.audit_warnings:
                    self.audit_warnings.append(note)
        elif kind == "result":
            if len(self.results) >= self.prompts_sent:
                raise CouncilError("multiple terminal results for a single submitted prompt")
            result = event.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("status"), str):
                raise CouncilError("missing result.status")
            sid = result.get("conversation_id")
            if self.conversation_id and sid and self.conversation_id != sid:
                raise CouncilError("conversation_id changed within the worker stream")
            if self.results:
                # A later turn's result must belong to a new turn of the same conversation:
                # agy 1.5.12 opens each turn with a user_input step and counts num_turns up.
                previous = self.results[-1]
                if not self.inputs_since_result:
                    raise CouncilError("terminal result without a new user turn; not accepted as the next turn")
                if not sid or sid != self.conversation_id:
                    raise CouncilError("later turn's result lacks the stream's conversation_id")
                turns, before = result.get("num_turns"), previous.get("num_turns")
                if isinstance(turns, int) and isinstance(before, int) and turns <= before:
                    raise CouncilError("later turn's result does not advance num_turns")
            if isinstance(result.get("response"), str):
                texts = [t for t in self.messages.values() if t.strip()]
                result["response"] = without_chatter(result["response"], texts)
            self.messages = {}
            self.result = result
            self.results.append(result)
            self.inputs_since_result = 0
            self.conversation_id = sid or self.conversation_id
        else:
            # Future event types are observational, never counted as success or
            # taken as permission to replay an uncertain attempt.
            self.unsafe_to_replay = True

    def outcome(self, returncode: int | None) -> tuple[bool, str]:
        if self.result is None:
            return False, "stream ended without a terminal result"
        if len(self.results) < self.prompts_sent:
            return False, f"stream ended before the terminal result of turn {len(self.results) + 1} (self-verification)"
        if returncode != 0:
            return False, str(self.result.get("error") or f"agy exited {returncode}")
        for index, result in enumerate(self.results):
            why = shortfall(result)
            if why:
                return False, ("self-verification turn: " if index else "") + why
        if self.init is None:
            return False, "SUCCESS without a validated init event"
        return True, ""


def user_message(prompt: str) -> bytes:
    return (json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n").encode("utf-8")


def classify(error: str, status: str | None = None) -> str:
    """Conservative diagnostics, not a promise of exactly-once agent work."""
    lower = error.lower()
    if status in {"CANCELED", "INTERRUPTED"}:
        return "cancelled"
    if any(s in lower for s in ("authentication required", "not authenticated", "sign in", "sign-in", "unauthorized", "invalid credential")):
        return "auth"
    if any(s in lower for s in ("quota", "credit", "usage limit", "subscription", "plan limit")):
        return "quota"
    if any(s in lower for s in ("invalid model selection", "unknown model", "model not found", "not recognized as a known model", "unsupported model")):
        return "model-rejected"
    if "ended early (print_timeout)" in lower:
        return "timeout"
    if re.search(r'conversation (?:"[^"]*" )?not found|unknown conversation|conversation does not exist', lower):
        return "stale-session"
    if re.search(r"\b(?:http|status(?: code)?)\s*[:=]?\s*(?:429|5\d\d)\b", lower) or "too many requests" in lower:
        return "transient"
    if "permission" in lower or "denied" in lower:
        return "permission"
    return "provider"
