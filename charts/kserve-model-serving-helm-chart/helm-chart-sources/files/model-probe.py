#!/usr/bin/env python3
# Licensed to the Apache Software Foundation (ASF) under one or more
# contributor license agreements. See the NOTICE file distributed with
# this work for additional information regarding copyright ownership.
# The ASF licenses this file to You under the Apache License, Version 2.0
# (the "License"); you may not use this file except in compliance with
# the License. You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Synthetic remote qualification using the generated models in vLLM's OpenAI SDK.

Run inside a client namespace using the already-qualified serving image. Credentials
are injected through Secret references, never printed. Only synthetic responses are
written as contract-test artifacts; no tenant documents or prompts are used.
"""

import json
import os
import socket
import ssl
from pathlib import Path
import time
import urllib.error
import urllib.request



def external_tls_peer():
    # Establish an authenticated, reachable peer outside the predictor policy.
    # The predictor tests this same IP, so a DNS outage cannot look like isolation.
    host = "huggingface.co"
    with socket.create_connection((host, 443), timeout=5) as connection:
        with ssl.create_default_context().wrap_socket(connection, server_hostname=host) as peer:
            return {"host": host, "address": peer.getpeername()[0]}


def raw_record(response):
    return {"response": json.loads(response.text), "httpStatus": response.status_code,
            "contentType": response.headers.get("content-type", "")}


def main():
    from openai import AuthenticationError, BadRequestError, OpenAI
    records = []
    selected = json.loads(os.environ["MODEL_PROBE_TARGETS"])
    reply_schemas = json.loads(os.environ["MODEL_PROBE_REPLY_SCHEMAS"])
    for index, target in enumerate(selected):
        client = OpenAI(base_url=target["baseUrl"], api_key=os.environ["MODEL_KEY_" + str(index)], timeout=300)
        model = target["name"]
        available = client.models.list()
        assert model in [entry.id for entry in available.data], "Served model name mismatch: " + model
        # A missing/wrong token must be rejected rather than reaching inference.
        try:
            with urllib.request.urlopen(target["baseUrl"] + "/models", timeout=30):
                raise AssertionError("Request without a key was accepted: " + model)
        except urllib.error.HTTPError as error:
            assert error.code == 401, "Missing key did not return 401: " + model
        unauthenticated = OpenAI(base_url=target["baseUrl"], api_key="deliberately-invalid-probe-key", timeout=30)
        try:
            unauthenticated.models.list()
        except AuthenticationError:
            pass
        else:
            raise AssertionError("Invalid API key was accepted: " + model)
        for case, limit, response_format in (("plain", 32, None), ("json", 128, {"type": "json_object"}),
                                              ("length", 1, None)):
            parameters = {"model": model, "max_tokens": limit, "temperature": 0,
                          "messages": [{"role": "system", "content": "Return a JSON object with an array named colours."},
                                       {"role": "user", "content": "List ten colours."}]}
            if response_format:
                parameters["response_format"] = response_format
            raw_reply = client.chat.completions.with_raw_response.create(**parameters)
            reply = raw_reply.parse()
            if case == "json":
                assert isinstance(json.loads(reply.choices[0].message.content), dict), "JSON mode returned a non-object"
            if case == "length":
                assert reply.choices[0].finish_reason == "length", "Expected finish_reason length"
            # Preserve the actual server body, including omitted fields. SDK
            # model_dump fills defaults and would hide a missing required field.
            records.append({"model": model, "case": case, **raw_record(raw_reply)})
        for agent, definition in reply_schemas.items():
            started = time.monotonic()
            system = ("Extract the entities and activities from the input document. Return document_id probe-doc and all required arrays."
                      if agent == "indexical" else
                      "The proposed activity has no matching options. Return outcome new, option_id null, and a short rationale.")
            input_document = ({"document_id": "probe-doc", "pages": [{"page": 1, "text": "Alice met Bob in London."}], "ner_mentions": []}
                              if agent == "indexical" else {"activity": "synthetic meeting", "options": []})
            try:
                result = client.chat.completions.with_raw_response.create(
                    model=model, max_tokens=2048, temperature=0,
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": json.dumps(input_document)}],
                    response_format={"type": "json_schema", "json_schema": {
                        "name": agent + "_reply", "strict": True, "schema": definition["schema"]}})
            except BadRequestError as error:
                records.append({"model": model, "case": "schema-" + agent, "replySchemaSha256": definition["sha256"],
                                "firstSchemaRequestSeconds": time.monotonic() - started,
                                "refusal": {"status": error.status_code, "reason": str(error)}})
            else:
                records.append({"model": model, "case": "schema-" + agent, "replySchemaSha256": definition["sha256"],
                                "firstSchemaRequestSeconds": time.monotonic() - started,
                                **raw_record(result)})
        # Calibrate with real reported token usage; do not assume different
        # tokenizers count the same repeated text identically.
        context = target["contextLimit"]
        count = context // 2
        for _ in range(5):
            near = client.chat.completions.with_raw_response.create(
                model=model, max_tokens=1,
                messages=[{"role": "user", "content": "Name a colour. " + " blue" * count}])
            answer = near.parse()
            tokens = answer.usage.prompt_tokens
            if context * 0.9 <= tokens < context:
                records.append({"model": model, "case": "near-context", **raw_record(near)})
                break
            count = max(1, int(count * (context - 128) / tokens))
        else:
            raise AssertionError("Could not qualify near-context input: " + model)
        try:
            client.chat.completions.create(model=model, max_tokens=1,
                messages=[{"role": "user", "content": " blue" * (count * 3)}])
        except BadRequestError:
            pass
        else:
            raise AssertionError("Oversize input was not refused: " + model)
        chunks = list(client.chat.completions.create(model=model, max_tokens=32, stream=True,
                      messages=[{"role": "user", "content": "Name two colours."}]))
        assert chunks and any(chunk.choices and chunk.choices[0].finish_reason for chunk in chunks), "Incomplete stream"
    output = json.dumps(records, sort_keys=True)
    print(output, flush=True)
    print(json.dumps({"egressControl": external_tls_peer()}), flush=True)
    if os.environ.get("MODEL_PROBE_REPORT_DIR"):
        directory = Path(os.environ["MODEL_PROBE_REPORT_DIR"])
        (directory / "responses.json").write_text(output)
        (directory / "agent-schemas.json").write_text(json.dumps(reply_schemas, sort_keys=True))


if __name__ == "__main__":
    succeeded = False
    try:
        main()
        succeeded = True
    finally:
        if os.environ.get("MODEL_PROBE_REPORT_DIR"):
            directory = Path(os.environ["MODEL_PROBE_REPORT_DIR"])
            marker = directory / "probe.status.tmp"
            marker.write_text("ok" if succeeded else "failed")
            marker.replace(directory / "probe.status")
        # Classic Istio sidecars otherwise keep completed Jobs running indefinitely.
        # Native-sidecar clusters do not need this; failure here must not hide the probe result.
        try:
            request = urllib.request.Request("http://127.0.0.1:15020/quitquitquit", data=b"", method="POST")
            urllib.request.urlopen(request, timeout=5).close()
        except (OSError, urllib.error.URLError):
            pass
