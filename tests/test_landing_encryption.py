import gzip
import os

import pyrage
import pytest

from chat_archive import crypt, landing


@pytest.fixture()
def key(monkeypatch):
    identity = pyrage.x25519.Identity.generate()
    monkeypatch.setenv("CHAT_ARCHIVE_LANDING_RECIPIENTS", str(identity.to_public()))
    return identity


@pytest.fixture()
def src(tmp_path):
    f = tmp_path / "chat.jsonl"
    f.write_bytes(os.urandom(3 << 20) + b"synthetic line\n" * 100_000)  # larger than one read
    return f


def _open(path, key):
    return gzip.decompress(pyrage.decrypt(path.read_bytes(), [key]))


def test_off_by_default(tmp_path, src, monkeypatch):
    monkeypatch.delenv("CHAT_ARCHIVE_LANDING_RECIPIENTS", raising=False)
    landed = landing.store(src, "fake", "versioned", tmp_path / "l")
    assert landed.landing_path.endswith(".gz")
    assert gzip.decompress((tmp_path / "l" / landed.landing_path).read_bytes()) == src.read_bytes()


@pytest.mark.parametrize("mode", ["versioned", "latest"])
def test_originals_land_encrypted(tmp_path, src, key, mode):
    root = tmp_path / "l"
    landed = landing.store(src, "fake", mode, root, live_key="chat.jsonl")
    [f] = [p for p in root.rglob("*") if p.is_file()]
    assert str(f.relative_to(root)) == landed.landing_path and f.name.endswith(".gz.age")
    assert f.stat().st_mode & 0o777 == 0o600
    assert f.read_bytes().startswith(b"age-encryption.org/v1") and _open(f, key) == src.read_bytes()
    assert crypt.original_sha256(f, [key]) == landed.sha256
    if mode == "versioned":
        assert not landing.store(src, "fake", mode, root).stored


def test_a_bad_recipient_stops_the_import(tmp_path, src, monkeypatch):
    monkeypatch.setenv("CHAT_ARCHIVE_LANDING_RECIPIENTS", "age1nonsense")
    with pytest.raises(ValueError):
        landing.store(src, "fake", "versioned", tmp_path / "l")
    assert not (tmp_path / "l").exists()


def test_a_read_error_stays_an_oserror_and_leaves_nothing(tmp_path, src, key, monkeypatch):
    def broken(self, n=-1):
        self.error = OSError(5, "synthetic")
        raise self.error

    monkeypatch.setattr(crypt._Source, "read", broken)
    with pytest.raises(OSError) as e:
        landing.store(src, "fake", "latest", tmp_path / "l", live_key="k")
    assert e.value.errno == 5 and not [p for p in (tmp_path / "l").rglob("*") if p.is_file()]


def test_a_live_plaintext_copy_is_replaced(tmp_path, src, key, monkeypatch):
    root = tmp_path / "l"
    with monkeypatch.context() as m:
        m.delenv("CHAT_ARCHIVE_LANDING_RECIPIENTS")
        landing.store(src, "fake", "latest", root, live_key="k")
    landing.store(src, "fake", "latest", root, live_key="k")
    assert [p.name for p in (root / "fake" / "live").iterdir()] == ["k.gz.age"]


@pytest.fixture()
def plain(tmp_path, src, monkeypatch):
    with monkeypatch.context() as m:
        m.delenv("CHAT_ARCHIVE_LANDING_RECIPIENTS", raising=False)
        landed = landing.store(src, "fake", "versioned", tmp_path / "l")
    return tmp_path / "l", tmp_path / "l" / landed.landing_path


def test_encrypt_existing(plain, src, key):
    root, old = plain
    moves = []
    assert landing.encrypt_existing(root, crypt.recipients(), [key], lambda a, b: moves.append((a, b))) == {"encrypted": 1, "failed": 0}
    [new] = [p for p in root.rglob("*") if p.is_file()]
    assert new.name == old.name + ".age" and _open(new, key) == src.read_bytes()
    assert moves == [(str(old.relative_to(root)), str(new.relative_to(root)))]
    assert landing.encrypt_existing(root, crypt.recipients(), [key], None) == {"encrypted": 0, "failed": 0}


def test_encrypt_existing_keeps_the_plaintext_when_it_cannot_verify(plain, key):
    root, old = plain
    before = old.read_bytes()
    wrong = pyrage.x25519.Identity.generate()
    assert landing.encrypt_existing(root, crypt.recipients(), [wrong], None) == {"encrypted": 0, "failed": 1}
    assert [p for p in root.rglob("*") if p.is_file()] == [old] and old.read_bytes() == before


def test_encrypt_existing_resumes_after_an_interruption(plain, src, key):
    root, old = plain

    def broken(*a):
        raise RuntimeError("synthetic database error")

    assert landing.encrypt_existing(root, crypt.recipients(), [key], broken)["failed"] == 1
    assert old.exists()
    assert landing.encrypt_existing(root, crypt.recipients(), [key], lambda *a: None) == {"encrypted": 1, "failed": 0}
    assert not old.exists()


def test_identity_file(tmp_path, key):
    f = tmp_path / "key.txt"
    f.write_text(f"# created: synthetic\n{key}\n")
    assert len(crypt.load_identities(f)) == 1
    f.write_text("nothing here\n")
    with pytest.raises(ValueError):
        crypt.load_identities(f)
