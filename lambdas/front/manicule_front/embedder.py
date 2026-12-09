"""Embeds lean_search's semantic queries with OpenAI, for the instance to
compare against its stored vectors.  The Lean server can't reach OpenAI
(its user has no network), so the front does it.

The key lives in a SecureString SSM parameter the deployer names
(openaiKeyParameter); without one, semantic search is off and nothing goes
to OpenAI.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

URL = "https://api.openai.com/v1/embeddings"
MODEL = "text-embedding-3-small"
DIMENSIONS = 512
TIMEOUT = 5.0
KEY_SECONDS = 300.0


class EmbedError(Exception):
    """OpenAI couldn't embed the query; the message says why, for a client."""


class QueryEmbedder:
    def __init__(
        self,
        ssm: Any,
        parameter: str | None,
        clock: Callable[[], float] = time.monotonic,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> None:
        self.ssm, self.parameter, self.clock, self.opener = ssm, parameter or None, clock, opener
        self._key: str | None = None
        self._key_at = 0.0

    @property
    def enabled(self) -> bool:
        return self.parameter is not None

    def key(self) -> str:
        if self._key is None or self.clock() - self._key_at > KEY_SECONDS:
            try:
                reply = self.ssm.get_parameter(Name=self.parameter, WithDecryption=True)
            except Exception as err:
                raise EmbedError(f"the OpenAI key parameter couldn't be read ({type(err).__name__})") from None
            self._key, self._key_at = reply["Parameter"]["Value"], self.clock()
        return self._key

    def embed(self, text: str) -> str:
        """The query's vector: base64 of 512 little-endian float32 values."""
        return self.embed_many([text])[0]

    def embed_many(self, texts: list[str]) -> list[str]:
        """Vectors for several texts, in order, from one request."""
        body = json.dumps({"model": MODEL, "input": texts, "dimensions": DIMENSIONS, "encoding_format": "base64"})
        request = urllib.request.Request(
            URL,
            data=body.encode(),
            headers={"Authorization": f"Bearer {self.key()}", "Content-Type": "application/json"},
        )
        try:
            with self.opener(request, timeout=TIMEOUT) as response:
                data = sorted(json.loads(response.read())["data"], key=lambda d: d["index"])
            vectors = [d["embedding"] for d in data]
            if len(vectors) != len(texts):
                raise EmbedError("OpenAI's answer had the wrong number of embeddings")
            return vectors
        except urllib.error.HTTPError as err:
            raise EmbedError(f"OpenAI answered {err.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise EmbedError(f"OpenAI couldn't be reached ({err})") from None
        except (ValueError, KeyError, IndexError):
            raise EmbedError("OpenAI's answer wasn't an embedding") from None
