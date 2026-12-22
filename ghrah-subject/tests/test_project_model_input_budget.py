from contextlib import contextmanager
from unittest.mock import AsyncMock

import pytest
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.chat.actor import Message, ModelError
from ghrah.legacy.chat.content import ContentBlock
from ghrah.project_runtime.project_model import MAX_INPUT_BYTES, ProjectTextModel
from ghrah.project_runtime.room_model_assets import TOKEN_BYTES
from ghrah_kernel.payloads import encode_payload


async def test_text_budget_matches_actual_ipc_and_rejects_before_model_contact(monkeypatch):
    class Assets:
        @contextmanager
        def lease(self, claim, domain, messages):
            assert messages[0].room == ("project", "room")
            yield "a" * TOKEN_BYTES

    class Caller:
        open_receipt = AsyncMock(return_value={"handle_id": "handle", "domain_id": "domain"})
        close = AsyncMock()

    model = ProjectTextModel(Caller(), "/model", "domain", AgentRun("agent", "run"), Assets(), None)
    exchanged = []

    async def infer(handle, request):
        assert handle == "handle"
        exchanged.append(request)
        return {"text": "完成"}

    monkeypatch.setattr(model, "_infer", infer)
    blocks = (ContentBlock("image", "1" * 32),)

    def messages(text):
        return (Message("user", text, blocks, ("project", "room")),)

    measured = model.measure_input(messages("中文"), (), "call")
    assert not exchanged and Caller.open_receipt.await_count == 0
    assert measured.fits_ipc and measured.fits_model_context is None
    assert (await model.step_for_turn(messages("中文"), (), "call")).text == "完成"
    assert exchanged[0]["attachment_token"] == "a" * TOKEN_BYTES
    assert measured.encoded_bytes == len(encode_payload(exchanged[0]))
    at_limit = "中文" + "x" * (MAX_INPUT_BYTES - measured.encoded_bytes)
    assert model.measure_input(messages(at_limit), (), "call").encoded_bytes == MAX_INPUT_BYTES
    assert (await model.step_for_turn(messages(at_limit), (), "call")).text == "完成"
    too_large = messages(at_limit + "x")
    assert not model.measure_input(too_large, (), "call").fits_ipc
    with pytest.raises(ModelError) as declined:
        await model.step_for_turn(too_large, (), "call")
    assert declined.value.code == "MODEL_INPUT_TOO_LARGE"
    assert len(exchanged) == Caller.open_receipt.await_count == 2


@pytest.mark.parametrize(
    ("feature", "error"),
    [
        ("supports_vision", "MODEL_IMAGE_UNSUPPORTED"),
        ("supports_attachments", "MODEL_ATTACHMENT_UNSUPPORTED"),
    ],
)
async def test_switched_endpoint_rejects_incompatible_assets_before_dispatch(
    monkeypatch, feature, error
):
    model = ProjectTextModel(None, "/model", "domain", AgentRun("agent", "run"), None, "next")
    exchange = AsyncMock(
        return_value={"revision": "new", "supports_tool_calls": False, feature: False}
    )
    monkeypatch.setattr(model, "_exchange", exchange)
    assert await model.prepare(None) == "new"
    item = Message("user", "", (ContentBlock("image", "1" * 32),), ("project", "room"))
    with pytest.raises(ModelError) as denied:
        model.measure_input((item,), (), "step")
    assert denied.value.code == error
    assert exchange.await_count == 1
