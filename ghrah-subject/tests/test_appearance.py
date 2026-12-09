import asyncio
import base64
from pathlib import Path

import pytest
from ghrah_subject import appearance
from ghrah_subject.appearance import Appearance, browser_routes
from ghrah_subject.storage import SubjectError, open_database

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aGfkAAAAASUVORK5CYII="
)
CHOICES = {"mode": "dark", "text_scale": 125, "transparency": 40}


def stage(store: Appearance, data: bytes = PNG) -> str:
    upload_id = store.begin(filename="背景.png").value["upload_id"]
    for part in (data[:20], data[20:]):
        store.append(upload_id=upload_id, data=base64.b64encode(part).decode("ascii"))
    assert store.finish(upload_id=upload_id).value == {"image_id": upload_id}
    return upload_id


@pytest.mark.asyncio
async def test_instance_appearance_migration_replacement_and_restart(tmp_path: Path) -> None:
    database = tmp_path / "project.sqlite3"
    with open_database(database) as db:
        db.execute("DROP TABLE instance_appearance")
        db.execute("PRAGMA user_version = 8")

    with open_database(database) as db:
        store = Appearance(db)
        initial = {
            "revision": 0,
            "mode": "system",
            "text_scale": 100,
            "transparency": 65,
            "image": None,
        }
        assert store.read() == initial
        first = stage(store)
        assert store.read() == initial
        with pytest.raises(SubjectError, match="已更换或移除"):
            store.read_image(image_id=first, offset=0)
        saved = store.save(expected_revision=0, **CHOICES, replace_image=True, image_id=first)
        assert saved.changed and not saved.value["conflict"]
        assert saved.value["appearance"]["image"] == {
            "image_id": first,
            "filename": "背景.png",
            "mime": "image/png",
            "width": 1,
            "height": 1,
            "size": len(PNG),
        }
        assert (
            store.save(expected_revision=1, **CHOICES).value["appearance"]["image"]["image_id"]
            == first
        )
        replacement = stage(store)
        conflict = store.save(
            expected_revision=1, **CHOICES, replace_image=True, image_id=replacement
        )
        assert not conflict.changed and conflict.value == {
            "conflict": True,
            "appearance": store.read(),
        }
        assert store.read()["image"]["image_id"] == first
        store.save(expected_revision=2, **CHOICES, replace_image=True, image_id=replacement)
        with pytest.raises(SubjectError, match="已更换或移除"):
            store.read_image(image_id=first, offset=0)
        store.close()

    with open_database(database) as db:
        store = Appearance(db)
        assert store.read()["revision"] == 3
        assert store.read()["mode"] == "dark"
        readback = store.read_image(image_id=replacement, offset=0)
        assert base64.b64decode(readback["data"]) == PNG
        assert readback["next_offset"] is None
        store.save(expected_revision=3, **CHOICES, replace_image=True, image_id=None)
        assert store.read()["image"] is None
        assert db.execute("SELECT content FROM instance_appearance").fetchone()[0] is None


@pytest.mark.asyncio
async def test_instance_appearance_rejects_invalid_images_and_cleans_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_database(tmp_path / "project.sqlite3") as db:
        store = Appearance(db)
        upload_id = store.begin(filename="损坏的图片.png").value["upload_id"]
        store.append(upload_id=upload_id, data=base64.b64encode(b"invalid image").decode("ascii"))
        with pytest.raises(SubjectError) as invalid:
            store.finish(upload_id=upload_id)
        assert invalid.value.code == "INVALID_PACKAGE"
        assert not store.abort(upload_id=upload_id).changed
        with pytest.raises(SubjectError) as too_many_pixels:
            stage(store, PNG[:16] + (16_000_001).to_bytes(4, "big") + PNG[20:])
        assert too_many_pixels.value.code == "TOO_LARGE"

        upload_id = stage(store)
        assert store.abort(upload_id=upload_id).changed
        with pytest.raises(SubjectError, match="上传已过期"):
            store.save(expected_revision=0, **CHOICES, replace_image=True, image_id=upload_id)
        assert store.read()["revision"] == 0

        monkeypatch.setattr(appearance, "UPLOAD_SECONDS", 0)
        upload_id = store.begin(filename="过期.png").value["upload_id"]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not store.abort(upload_id=upload_id).changed
        store.close()


def test_appearance_routes_require_access_to_all_operations() -> None:
    actions = list(appearance.ACTIONS)
    assert browser_routes(actions[:-1]) == []
    routes = browser_routes(actions)
    assert {route["method"] for route in routes} == {"GET", "POST"}
    assert next(route for route in routes if "upload" in route)["upload"]["max_bytes"] == 8 << 20
