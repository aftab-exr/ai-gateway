import json

import httpx

from app.providers.openai_compat import OpenAICompatibleProvider
from app.schemas.openai import ChatCompletionRequest, ChatMessage

TOOL = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "Read a workspace file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
}
CALL = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "read_file", "arguments": '{"path":"README.md"}'},
}


async def test_tool_calls_round_trip() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["tools"] == [TOOL]
        assert payload["tool_choice"] == "auto"
        assert payload["parallel_tool_calls"] is False
        assert payload["messages"][-1]["tool_call_id"] == "call_1"
        return httpx.Response(200, json={
            "choices": [{
                "message": {"role": "assistant", "content": None, "tool_calls": [CALL]},
                "finish_reason": "tool_calls",
            }],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as server:
        provider = OpenAICompatibleProvider(
            name="test", base_url="https://test.example/v1",
            api_key="test", http_client=server,
        )
        result = await provider.chat(ChatCompletionRequest(
            model="auto",
            messages=[
                ChatMessage(role="assistant", tool_calls=[CALL]),
                ChatMessage(role="tool", tool_call_id="call_1", content="contents"),
            ],
            tools=[TOOL], tool_choice="auto", parallel_tool_calls=False,
        ), "model")
    assert result.choices[0].message.tool_calls == [CALL]
    assert result.choices[0].message.content is None
    assert result.choices[0].finish_reason == "tool_calls"


async def test_stream_tool_call_delta_survives_serialization() -> None:
    delta = {"tool_calls": [{"index": 0, **CALL}]}

    def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["stream_options"] == {"include_usage": True}
        assert payload["tools"] == [TOOL]
        frame = {"choices": [{"index": 0, "delta": delta, "finish_reason": "tool_calls"}]}
        return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as server:
        provider = OpenAICompatibleProvider(
            name="test", base_url="https://test.example/v1",
            api_key="test", http_client=server,
        )
        chunks = [chunk async for chunk in provider.chat_stream(ChatCompletionRequest(
            model="auto", messages=[ChatMessage(role="user", content="Read file")],
            tools=[TOOL], stream=True, stream_options={"include_usage": True},
        ), "model")]
    assert chunks[0].choices[0].delta.tool_calls == delta["tool_calls"]
    assert json.loads(chunks[0].model_dump_json(exclude_none=True))["choices"][0]["delta"] == delta
