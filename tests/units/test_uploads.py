from io import BytesIO

import pytest
from starlette.datastructures import UploadFile

from focus.core.uploads import read_upload


class TestReadUpload:
    async def test_under_limit_returns_bytes(self):
        file = UploadFile(file=BytesIO(b"hello"))
        assert await read_upload(file) == b"hello"

    async def test_over_limit_raises_413(self, monkeypatch):
        import focus.core.uploads as uploads

        monkeypatch.setattr(uploads, "MAX_UPLOAD_SIZE", 4)
        file = UploadFile(file=BytesIO(b"12345"))
        from starlette.exceptions import HTTPException

        with pytest.raises(HTTPException) as exc:
            await read_upload(file)
        assert exc.value.status_code == 413
