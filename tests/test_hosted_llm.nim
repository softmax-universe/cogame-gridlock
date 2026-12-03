## Hosted calls must reach the native sidecar without provider credentials.
include "../src/gridlock/llm"

block:
  putEnv("COWORLD_LLM_ENDPOINT", "http://127.0.0.1:9100/")
  putEnv("COWORLD_LLM_MODEL", "anthropic/claude-sonnet-4.6")
  putEnv("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", "http://retired.invalid")
  putEnv("ANTHROPIC_API_KEY", "local-key-must-not-be-used")
  let client = newLlmClient(128, "claude-haiku-4-5-20251001")
  for slot in 0 .. 1:
    let request = client.requestFor("rules", "private view", slot)
    doAssert request.url == "http://127.0.0.1:9100/v1/messages"
    doAssert request.headers["X-Coworld-Player-Slot"] == $slot
    let body = parseJson(request.body)
    doAssert body["model"].getStr() == "anthropic/claude-sonnet-4.6"
    doAssert not body.hasKey("anthropic_version")
    doAssert not body.hasKey("output_config")
  delEnv("COWORLD_LLM_MODEL")
  let missingModel = newLlmClient(128, "")
  doAssert missingModel.disabled
  doAssert missingModel.model.len == 0
  echo "hosted sidecar routing and seat attribution passed"

block:
  ## The bundled prompt player's manifest env must produce a request that
  ## strict hosted routing accepts for Haiku 5.5: temperature exactly 1 (the
  ## sidecar drops it on Messages), no top_p and no thinking block.
  let manifest = parseJson(readFile(currentSourcePath().parentDir().parentDir() /
    "coworld_manifest_template.json"))
  let env = manifest["player"][0]["env"]
  doAssert manifest["player"][0]["id"].getStr() == "prompt"
  doAssert env["COWORLD_LLM_MODEL"].getStr() == "anthropic/claude-haiku-5.5"
  delEnv("COWORLD_LLM_TEMPERATURE")
  for key, value in env.pairs:
    putEnv(key, value.getStr())
  putEnv("COWORLD_LLM_ENDPOINT", "http://127.0.0.1:9100/")
  let client = newLlmClient(128, "")
  let body = parseJson(client.requestFor("rules", "private view", 0).body)
  doAssert body["model"].getStr() == "anthropic/claude-haiku-5.5"
  doAssert body["temperature"].getFloat() == 1.0
  doAssert not body.hasKey("top_p")
  doAssert not body.hasKey("thinking")
  for key in ["COWORLD_LLM_ENABLED", "COWORLD_LLM_MODEL", "COWORLD_LLM_TEMPERATURE",
      "PLAYER_PROMPT"]:
    delEnv(key)
  echo "bundled prompt player request shape passed"

import std/unittest
import gridlock/roster

suite "private prompt parity":
  test "registration and hosted renderer agree after whitespace and rune limits":
    var text = "  "
    for _ in 0 .. 4000: text.add("雪")
    text.add("  ")
    var seats = initRoster(@["a", "b", "c", "d"])
    seats.applyRegistration(0, %*{"type": "register", "kind": "prompt",
      "scripted": newJNull(), "policy": "fixture", "prompt": text})
    for retry in [false, true]:
      check userMessage(SeatRequest(prompt: text, viewJson: "{}"), retry) ==
        userMessage(SeatRequest(prompt: seats.seats[0].prompt, viewJson: "{}"), retry)
