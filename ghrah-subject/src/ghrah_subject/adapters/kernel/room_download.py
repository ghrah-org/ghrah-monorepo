"""将已经核定作用域的附件只读查询接到内核下载通道。"""

from dataclasses import asdict

from ghrah_kernel.channel_endpoint import DataEndpoint
from ghrah_kernel.provider import DownloadSource

from ...entity.common import SubjectError
from ...service.room_attachments.queries import RoomAttachmentQueries


def download_source(
    queries: RoomAttachmentQueries, scope: dict[str, str], arguments: dict
) -> DownloadSource:
    """元数据立即返回，内核接受通道后再逐块读取正文。"""
    if not isinstance(arguments, dict) or arguments.keys() != {"attachment_id"}:
        raise SubjectError("INVALID_ARGUMENT", "附件下载只接受附件标识")
    metadata, chunks = queries.content(**scope, attachment_id=arguments["attachment_id"])

    async def send(endpoint: DataEndpoint) -> None:
        for chunk in chunks:
            await endpoint.write(chunk)

    return DownloadSource(asdict(metadata), send)
