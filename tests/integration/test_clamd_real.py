"""Real ClamAV check. Skipped unless CLAMD_TEST_ADDRESS points at a running clamd, e.g.

    docker run -d --name clamav -p 127.0.0.1:33100:3310 clamav/clamav:stable
    CLAMD_TEST_ADDRESS=127.0.0.1:33100 pytest tests/integration/test_clamd_real.py

The EICAR file is the industry-standard harmless antivirus test string (it must be the whole file
for ClamAV's built-in signature to match).
"""

import os
from pathlib import Path

import pytest

from procurement.core.errors import AppError, ErrorCode
from procurement.services.imports.clamd import ClamdScanner

ADDRESS = os.environ.get("CLAMD_TEST_ADDRESS")
pytestmark = pytest.mark.skipif(not ADDRESS, reason="CLAMD_TEST_ADDRESS not set (no real clamd)")
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


async def test_real_clamd_ping_clean_and_infected(tmp_path: Path) -> None:
    assert ADDRESS
    scanner = ClamdScanner(ADDRESS, scan_timeout=60)
    assert await scanner.ping() is True
    clean = tmp_path / "clean.csv"
    clean.write_bytes(b"name,price\nbolt,1\n")
    assert await scanner.scan(clean) == "clean"
    bad = tmp_path / "eicar.csv"
    bad.write_bytes(EICAR)
    with pytest.raises(AppError) as err:
        await scanner.scan(bad)
    assert err.value.code is ErrorCode.MALWARE_DETECTED


async def test_real_clamd_unreachable_is_not_clean(tmp_path: Path) -> None:
    f = tmp_path / "a.csv"
    f.write_bytes(b"a,b\n")
    with pytest.raises(AppError) as err:
        await ClamdScanner("127.0.0.1:1", connect_timeout=0.5).scan(f)
    assert err.value.code is ErrorCode.MALWARE_SCAN_UNAVAILABLE
