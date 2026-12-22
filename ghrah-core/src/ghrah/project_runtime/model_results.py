"""Core 读取当前模型调用的共享结果，并验证字节完整性。"""

from hashlib import sha256

from ghrah.legacy.chat.actor import ModelError
from ghrah.project_runtime.model_contract import ACTION
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.payloads import decode_payload


async def read_model_result(
    caller: KernelClient, handle: str, call_id: str, receipt: object
) -> dict:
    """同一动作下只领取本次模型调用的冻结结果。"""
    if not isinstance(receipt, dict) or receipt.keys() != {"result_mapping"}:
        raise ModelError("INVALID_MODEL_OUTPUT")
    offer = receipt["result_mapping"]
    if (
        not isinstance(offer, dict)
        or offer.keys() != {"token", "length", "version"}
        or not isinstance(offer["token"], str)
        or not isinstance(offer["version"], str)
        or type(offer["length"]) is not int
        or offer["length"] <= 0
    ):
        raise ModelError("INVALID_MODEL_OUTPUT")
    payload, digest = bytearray(), sha256()
    async with caller.map_windows(
        handle, ACTION, {"call_id": call_id, "token": offer["token"]}, capacity=offer["length"]
    ) as windows:
        async for window in windows:
            end = len(payload) + len(window.data)
            if (
                window.version != offer["version"]
                or end > offer["length"]
                or window.eof != (end == offer["length"])
            ):
                raise ModelError("INVALID_MODEL_OUTPUT")
            payload.extend(window.data)
            digest.update(window.data)
    if len(payload) != offer["length"] or digest.hexdigest() != offer["version"]:
        raise ModelError("INVALID_MODEL_OUTPUT")
    try:
        result = decode_payload(payload)
    except (ValueError, RecursionError) as exc:
        raise ModelError("INVALID_MODEL_OUTPUT") from exc
    if not isinstance(result, dict):
        raise ModelError("INVALID_MODEL_OUTPUT")
    return result
