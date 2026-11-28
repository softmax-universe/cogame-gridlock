"""Actual game and four player sockets against a local native HTTP fixture."""

import contextlib
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GAME, PLAYER, REPLAY_CHECK = (str(Path(arg).resolve()) for arg in sys.argv[1:4])
SOURCE_REVISION = sys.argv[4]
assert len(SOURCE_REVISION) == 40 and all(
    c in "0123456789abcdef" for c in SOURCE_REVISION
)
for flow in (
    "accepted",
    "fenced",
    "invalid",
    "ambiguous",
    "missing-endpoint",
    "missing-model",
    "sampled",
    "greedy-null",
    "greedy-tokens",
    "provider-error",
):
    calls = {}

    class Provider(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            slot = int(self.headers["X-Coworld-Player-Slot"])
            assert self.path == "/v1/messages" and slot in range(4)
            assert request["temperature"] == (1 if flow == "sampled" else 0)
            if flow == "invalid" and slot == 0:
                text = "private-invalid-response"
            elif flow == "ambiguous" and slot == 0:
                text = '{"dispatch":65} {"dispatch":40}'
            elif flow == "fenced":
                text = '```json\n{"dispatch":65}\n```'
            else:
                text = '{"dispatch":65}'
            call_id = str(uuid.uuid4())
            body = {
                "id": "msg_" + call_id,
                "model": "fixture/served",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": text}],
                "usage": {
                    "input_tokens": 32768
                    if flow in {"sampled", "greedy-tokens"}
                    else 12,
                    "output_tokens": 4,
                },
            }
            if flow == "greedy-null":
                body["sampling_evidence"] = None
            if flow in {"sampled", "greedy-tokens"}:
                body["sampling_evidence"] = {
                    "policy_revision": "a" * 64,
                    "tokenizer_revision": "b" * 64,
                    "chat_template": "fixture-template",
                    "sampling": "full_softmax_temperature_one"
                    if flow == "sampled"
                    else "greedy",
                    "enable_thinking": False,
                    "max_new_tokens": request["max_tokens"],
                    "max_sequence_length": 65536,
                    "sampling_seed": 7,
                    "eos_token_ids": [4],
                    "prompt_token_ids": list(range(32768)),
                    "completion_token_ids": [3, 4],
                    "behavior_log_probs": [-0.5, -0.3] if flow == "sampled" else None,
                    "stop_reason": "eos",
                    "response": text,
                }
            if flow == "provider-error" and slot == 0:
                body = {"error": {"message": "private-provider-error"}}
            calls[call_id] = (request, body)
            encoded = json.dumps(body).encode()
            self.send_response(429 if flow == "provider-error" and slot == 0 else 200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(encoded)))
            self.send_header("X-Softmax-Llm-Call-Id", call_id)
            if flow in {"sampled", "greedy-tokens"}:
                self.send_header("X-Coworld-Checkpoint-Sha256", "a" * 64)
                self.send_header("X-Coworld-Tokenizer-Sha256", "b" * 64)
                self.send_header("X-Coworld-Chat-Template-Sha256", "c" * 64)
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *_args):
            pass

    provider = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    provider_thread = threading.Thread(target=provider.serve_forever)
    provider_thread.start()
    if len(sys.argv) == 6:
        target = Path(sys.argv[5]) / flow
        target.mkdir(parents=True, mode=0o700, exist_ok=False)
        output_context = contextlib.nullcontext(target)
    else:
        output_context = tempfile.TemporaryDirectory()
    with output_context as directory:
        output = Path(directory)
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        config = {
            "num_agents": 4,
            "seed": 7,
            "tokens": ["t" + str(i) for i in range(4)],
            "episodeTicks": 72,
            "turnTicks": 24,
            "wallClockBudgetSeconds": 60,
            "episodeTimeoutSeconds": 180,
            "playerConnectTimeoutSeconds": 10,
            "minTurnSpacingSeconds": 0,
            "gameOverTicks": 0,
        }
        (output / "config.json").write_text(json.dumps(config))
        env = {
            **os.environ,
            "COGAME_HOST": "127.0.0.1",
            "COGAME_PORT": str(port),
            "COGAME_CONFIG_URI": (output / "config.json").as_uri(),
            "COGAME_RESULTS_URI": (output / "results.json").as_uri(),
            "COGAME_SAVE_REPLAY_URI": (output / "replay.json").as_uri(),
            "COGAME_PLAYER_FAILURE_URI": (output / "player_failure.json").as_uri(),
            "COGAME_SAVE_TRAJECTORY_URI": (output / "trajectory.jsonl").as_uri(),
            "COWORLD_EPISODE_ID": str(uuid.uuid4()),
            "COWORLD_GAME_VERSION": "native-fixture-v1",
            "COWORLD_SOURCE_REVISION": SOURCE_REVISION,
            "COWORLD_LLM_ENABLED": "true",
            "COWORLD_LLM_ENDPOINT": (
                ""
                if flow == "missing-endpoint"
                else f"http://127.0.0.1:{provider.server_port}"
            ),
            "COWORLD_LLM_MODEL": "fixture/requested",
            "COWORLD_LLM_TEMPERATURE": "1" if flow == "sampled" else "0",
            "PLAYER_PROMPT": "private-guidance-fixture",
            "PLAYER_SCRIPTED": "",
        }
        if flow == "missing-model":
            env.pop("COWORLD_LLM_MODEL", None)
            env.pop("PLAYER_MODEL", None)
        processes, logs = [], []
        try:
            log = (output / "game.log").open("w")
            logs.append(log)
            processes.append(
                subprocess.Popen([GAME], cwd=ROOT, env=env, stdout=log, stderr=log)
            )
            for _ in range(100):
                if processes[0].poll() is not None:
                    raise AssertionError((output / "game.log").read_text())
                with socket.socket() as check:
                    if check.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.05)
            else:
                raise AssertionError("game socket never opened")
            for slot in range(4):
                log = (output / f"player{slot}.log").open("w")
                logs.append(log)
                player_env = {
                    **env,
                    "COWORLD_PLAYER_WS_URL": f"ws://127.0.0.1:{port}/player?slot={slot}&token=t{slot}",
                }
                processes.append(
                    subprocess.Popen(
                        [PLAYER], cwd=ROOT, env=player_env, stdout=log, stderr=log
                    )
                )
            for process in processes:
                assert process.wait(timeout=90) == 0
            for log in logs:
                log.flush()
            events = [
                json.loads(line)
                for line in (output / "trajectory.jsonl").read_text().splitlines()
            ]
            decisions, episode = events[:-1], events[-1]
            assert (output / "trajectory.jsonl").stat().st_mode & 0o777 == 0o600
            if flow in {
                "invalid",
                "ambiguous",
                "missing-endpoint",
                "missing-model",
                "provider-error",
            }:
                assert episode["status"] == "truncated"
                assert episode["participant_outcomes"] is None
                assert all(
                    v == "joined"
                    for v in episode["outcome"]["player_cleanup"].values()
                )
                assert not (output / "results.json").exists()
                assert not (output / "replay.json").exists()
                failure = json.loads((output / "player_failure.json").read_text())
                expected_kind = (
                    "episode_inconclusive"
                    if flow in {"provider-error", "missing-endpoint", "missing-model"}
                    else "player_error"
                )
                assert failure["kind"] == expected_kind, (flow, failure)
                assert failure["failed_policy_index"] == 0
                assert "failed to supply a valid routing plan" in failure["message"]
                if flow in {"missing-endpoint", "missing-model"}:
                    assert "no_credentials" in failure["message"]
                    assert len(calls) == 0
                    expected_attempts = 1
                else:
                    expected_attempts = 2
                assert any(
                    d["seat"] == "0"
                    and d["action_status"] == "rejected"
                    and d["executed_action"] is None
                    and d["selected_attempt_id"] is None
                    and len(d["attempts"]) == expected_attempts
                    for d in decisions
                )
                seen = set()
                for decision in decisions:
                    for attempt in decision["attempts"]:
                        assert attempt["inference_mode"] == "text_action"
                        if attempt["platform_call_id"] is None:
                            continue
                        call_id = attempt["platform_call_id"]
                        assert call_id not in seen
                        seen.add(call_id)
                        request, body = calls[call_id]
                        assert (
                            attempt["request"] == request
                            and json.loads(attempt["raw_response"]) == body
                        )
                        assert attempt["response_complete"] is True
                        assert attempt["response_reader_joined"] is True
                assert seen == set(calls)
                public = "".join(
                    (output / p).read_text()
                    for p in ["game.log", *(f"player{i}.log" for i in range(4))]
                ) + (output / "player_failure.json").read_text()
                for secret in (
                    "private-guidance-fixture",
                    "private-invalid-response",
                    "private-provider-error",
                ):
                    assert secret not in public
                print(
                    flow,
                    len(decisions),
                    "macros",
                    len(calls),
                    "native fixture failure surfaced without fallback",
                    flush=True,
                )
            else:
                assert (
                    episode["status"] == "completed"
                    and episode["outcome"]["final_tick"] == 72
                )
                assert not (output / "player_failure.json").exists()
                subprocess.run([REPLAY_CHECK, str(output / "replay.json")], check=True)
                replay = json.loads((output / "replay.json").read_text())
                assert replay["seed"] == 7
                assert len(replay["plans"]) == 12
                seen = set()
                for decision in decisions:
                    assert decision["execution"] is None
                    slot = int(decision["seat"])
                    view = decision["observation"]
                    assert view["turn_end_tick"] - view["turn_start_tick"] == 24
                    assert view["tick_hz"] == 24
                    plan = next(
                        row
                        for row in replay["plans"]
                        if row["seat"] == slot and row["turn"] == view["turn"]
                    )
                    actual = {
                        key: value
                        for key, value in plan.items()
                        if key not in {"turn", "seat", "source", "latency_ms"}
                    }
                    assert actual == decision["executed_action"]
                    for attempt in decision["attempts"]:
                        assert attempt["inference_mode"] == "text_action"
                        if attempt["platform_call_id"] is None:
                            continue
                        call_id = attempt["platform_call_id"]
                        assert call_id not in seen
                        seen.add(call_id)
                        request, body = calls[call_id]
                        assert (
                            attempt["request"] == request
                            and json.loads(attempt["raw_response"]) == body
                        )
                        assert attempt["response_complete"] is True
                        assert attempt["response_reader_joined"] is True
                        assert attempt["http_status"] == 200
                        assert attempt["prompt"][0]["content"] == request["system"]
                        assert (
                            attempt["prompt"][1]["content"]
                            == request["messages"][0]["content"]
                        )
                        if "model" in body:
                            assert attempt["model"] == "fixture/served"
                            assert (
                                attempt["input_tokens"]
                                == (32768 if flow in {"sampled", "greedy-tokens"} else 12)
                                and attempt["output_tokens"] == 4
                            )
                        if flow == "greedy-tokens":
                            assert len(attempt["prompt_token_ids"]) == 32768
                            assert (
                                attempt["sampled_token_ids"] == [3, 4]
                                and attempt["behavior_logprobs"] is None
                            )
                    assert decision["action_status"] == "accepted"
                    selected = next(
                        a
                        for a in decision["attempts"]
                        if a["attempt_id"] == decision["selected_attempt_id"]
                    )
                    assert (
                        selected["accepted"]
                        and selected["parsed_action"] == decision["executed_action"]
                    )
                assert seen == set(calls)
                public = (output / "replay.json").read_text() + "".join(
                    (output / p).read_text()
                    for p in ["game.log", *(f"player{i}.log" for i in range(4))]
                )
                for secret in (
                    "private-guidance-fixture",
                    "private-invalid-response",
                    "private-provider-error",
                ):
                    assert secret not in public
                print(
                    flow,
                    len(decisions),
                    "macros",
                    len(calls),
                    "native fixture joins",
                    flush=True,
                )
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)
            for log in logs:
                log.close()
    provider.shutdown()
    provider_thread.join()
    provider.server_close()
