"""Tests for Windows Subsystem for Linux data-path discovery (#92)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_monitor.utils import wsl
from claude_monitor.utils.wsl import WSLDetector


def test_wsl_detector_decodes_utf16_le_distro_output() -> None:
    raw = "Ubuntu\x00\nDebian\x00\n".encode("utf-16-le")

    assert WSLDetector.decode_distro_list(raw) == ["Ubuntu", "Debian"]


def test_wsl_detector_caches_detected_paths() -> None:
    calls = 0

    class FakeDetector(WSLDetector):
        def _detect_data_paths(self) -> list[str]:
            nonlocal calls
            calls += 1
            return [r"\\wsl$\Ubuntu\home\maciek\.claude\projects"]

    detector = FakeDetector()

    assert detector.data_paths() == [r"\\wsl$\Ubuntu\home\maciek\.claude\projects"]
    assert detector.data_paths() == [r"\\wsl$\Ubuntu\home\maciek\.claude\projects"]
    assert calls == 1


def _windows_with_distro(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wsl.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        wsl.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout="Ubuntu\n".encode("utf-16-le")),
    )


@pytest.mark.parametrize(
    "error",
    [
        PermissionError(13, "Access is denied"),
        OSError(64, "The specified network name is no longer available"),
    ],
)
def test_wsl_detector_treats_unreachable_home_root_as_no_wsl(
    monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    """Probing \\\\wsl$ on Windows without access must not crash startup (#231)."""
    _windows_with_distro(monkeypatch)

    def raise_error(self: Path, *args: object, **kwargs: object) -> bool:
        raise error

    monkeypatch.setattr(Path, "exists", raise_error)
    monkeypatch.setattr(Path, "is_dir", raise_error)

    assert WSLDetector().data_paths() == []


def test_wsl_detector_skips_user_home_it_cannot_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An access error on one user's projects dir skips only that candidate (#231)."""
    _windows_with_distro(monkeypatch)
    home = Path(r"\\wsl$") / "Ubuntu" / "home"
    denied = home / "piuser" / ".claude" / "projects"
    allowed = home / "maciek" / ".claude" / "projects"

    def is_dir(self: Path) -> bool:
        if self == denied:
            raise PermissionError(13, "Access is denied")
        return self in (home, allowed)

    monkeypatch.setattr(Path, "exists", lambda self, **k: self == home)
    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda self: (
            iter([home / "piuser", home / "maciek"]) if self == home else iter([])
        ),
    )

    assert WSLDetector().data_paths() == [str(allowed)]
