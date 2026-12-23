"""Discovery of a sample's images and the endpoints that serve them."""

import io
from collections.abc import Generator
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from spectra_inspector_server._database.on_disk_db import get_expected_files
from spectra_inspector_server._database.sample_images import find_sample_images
from spectra_inspector_server._file_tree_handling import EDAXPathHandler
from spectra_inspector_server.dependencies import get_database_session, get_settings
from spectra_inspector_server.main import app
from spectra_inspector_server.model import sampleImages
from spectra_inspector_server.settings import ENV_PREFIX


def _write_fileset(directory: Path, basename: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for sample_file in get_expected_files(directory / (basename + ".spd")).values():
        sample_file.write_text("not real EDAX data")


def _write_image(
    path: Path, size: tuple[int, int] = (40, 20), mode: str = "RGB"
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size).save(path)


def _names(root: Path, sample_id: str) -> list[str] | None:
    ph = EDAXPathHandler(root, init_db=True)
    found = find_sample_images(ph.database, sample_id)
    if found is None:
        return None
    return [path.relative_to(root).as_posix() for path in found]


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "data_root"
    _write_fileset(root / "C-1" / "session", "C-1 Map 1")
    _write_image(root / "C-1" / "C-1 BSE Map.png", (400, 200))
    _write_image(root / "C-1" / "slab 10.jpg")
    _write_image(root / "C-1" / "slab 2.jpg")
    _write_fileset(root / "C-2", "C-2 Map 1")
    return root


def test_images_come_from_the_nearest_directory_above(data_root: Path) -> None:
    _write_image(data_root / "elsewhere.png")
    assert _names(data_root, "C-1") == [
        "C-1/C-1 BSE Map.png",
        "C-1/slab 2.jpg",
        "C-1/slab 10.jpg",
    ]
    assert _names(data_root, "C-2") == ["elsewhere.png"]


def test_the_walk_stops_at_the_data_root(data_root: Path) -> None:
    _write_image(data_root.parent / "outside.png")
    assert _names(data_root, "C-2") == []


def test_unknown_sample(data_root: Path) -> None:
    assert _names(data_root, "C-99") is None


def test_script_output_and_other_files_are_ignored(data_root: Path) -> None:
    session = data_root / "C-1" / "session"
    for name in (
        "C-1 BSE Map_overlay.png",
        "C-1 Map 1_registration_check.png",
        "._slab.png",
    ):
        _write_image(session / name)
    (session / "notes.txt").write_text("notes")
    # none of them stops the walk; the fileset's own .bmp does not either
    assert _names(data_root, "C-1") == [
        "C-1/C-1 BSE Map.png",
        "C-1/slab 2.jpg",
        "C-1/slab 10.jpg",
    ]


def test_filesets_leading_to_different_directories(data_root: Path) -> None:
    _write_fileset(data_root / "C-1" / "other", "C-1 Map 2")
    _write_image(data_root / "C-1" / "other" / "cl.tif")
    assert _names(data_root, "C-1") == [
        "C-1/C-1 BSE Map.png",
        "C-1/slab 2.jpg",
        "C-1/slab 10.jpg",
        "C-1/other/cl.tif",
    ]


def test_scan_exclusions_apply(data_root: Path) -> None:
    (data_root / "scan_exclude.yaml").write_text('exclude: ["C-1/slab*"]\n')
    assert _names(data_root, "C-1") == ["C-1/C-1 BSE Map.png"]


def test_a_link_out_of_the_data_root_is_ignored(data_root: Path) -> None:
    _write_image(data_root.parent / "outside.png")
    (data_root / "C-2" / "link.png").symlink_to(data_root.parent / "outside.png")
    assert _names(data_root, "C-2") == []


@pytest.fixture
def client(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    monkeypatch.setenv(f"{ENV_PREFIX}DATA_ROOT", str(data_root))
    get_settings.cache_clear()
    get_database_session.cache_clear()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()
    get_database_session.cache_clear()


def _listing(client: TestClient, sample_id: str) -> sampleImages:
    response = client.get("/sample-images", params={"sample_id": sample_id})
    assert response.status_code == 200
    return sampleImages(**response.json())


def test_listing_gives_full_sizes(client: TestClient) -> None:
    first = _listing(client, "C-1").images[0]
    assert (first.path, first.name) == ("C-1/C-1 BSE Map.png", "C-1 BSE Map.png")
    assert (first.width, first.height) == (400, 200)


def test_listing_reports_an_exif_rotated_size(
    client: TestClient, data_root: Path
) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (400, 200)).save(data_root / "C-2" / "photo.jpg", exif=exif)
    (image,) = _listing(client, "C-2").images
    assert (image.width, image.height) == (200, 400)

    response = client.get(
        "/sample-image", params={"sample_id": "C-2", "path": image.path}
    )
    assert Image.open(io.BytesIO(response.content)).size == (200, 400)


def test_an_unreadable_image_is_left_out(client: TestClient, data_root: Path) -> None:
    (data_root / "C-2" / "broken.png").write_text("not a png")
    assert _listing(client, "C-2").images == []


def test_image_is_shrunk(client: TestClient) -> None:
    response = client.get(
        "/sample-image",
        params={"sample_id": "C-1", "path": "C-1/C-1 BSE Map.png", "max_size": 100},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(response.content)).size == (100, 50)


@pytest.mark.parametrize(
    ("array", "media_type", "extremes"),
    [
        (np.array([[1000, 3000]], dtype=np.uint16), "image/jpeg", (0, 255)),
        (np.zeros((1, 2, 4), dtype=np.uint8), "image/png", None),
    ],
)
def test_16_bit_and_transparent_images(
    client: TestClient,
    data_root: Path,
    array: np.ndarray,
    media_type: str,
    extremes: tuple[int, int] | None,
) -> None:
    Image.fromarray(array).save(data_root / "C-2" / "image.png")
    response = client.get(
        "/sample-image", params={"sample_id": "C-2", "path": "C-2/image.png"}
    )
    assert response.headers["content-type"] == media_type
    if extremes:
        pixels = np.asarray(Image.open(io.BytesIO(response.content)))
        assert abs(int(pixels.min()) - extremes[0]) < 5
        assert abs(int(pixels.max()) - extremes[1]) < 5


@pytest.mark.parametrize(
    ("sample_id", "path"),
    [
        ("C-99", "C-1/slab 2.jpg"),
        ("C-2", "C-1/slab 2.jpg"),
        ("C-1", "C-1/session/C-1 Map 1.bmp"),
        ("C-1", "../data_root/C-1/slab 2.jpg"),
    ],
)
def test_only_a_samples_own_images_are_served(
    client: TestClient, sample_id: str, path: str
) -> None:
    response = client.get(
        "/sample-image", params={"sample_id": sample_id, "path": path}
    )
    assert response.status_code == 404
