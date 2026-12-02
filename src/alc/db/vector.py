"""The pgvector `vector(n)` column type, without the numpy-based pgvector package.

Values are bound as pgvector's text form ("[0.1,0.2,…]") and cast on the server, so no
driver codec is needed. Reflection knows the type, so `alembic check` compares it.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.expression import ColumnElement
from sqlalchemy.types import UserDefinedType


def to_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


class Vector(UserDefinedType):
    cache_ok = True

    def __init__(self, dim: int | None = None) -> None:
        self.dim = dim

    def get_col_spec(self, **kw) -> str:
        return "VECTOR" if self.dim is None else f"VECTOR({self.dim})"

    def bind_processor(self, dialect):
        def process(value):
            if value is None or isinstance(value, str):
                return value
            return to_literal(value)

        return process

    def bind_expression(self, bindvalue):
        return _TextToVector(bindvalue)

    def result_processor(self, dialect, coltype):
        def process(value):
            if value is None or not isinstance(value, str):
                return value
            return [float(x) for x in value.strip("[]").split(",") if x]

        return process


class _TextToVector(ColumnElement):
    """CAST(CAST(:param AS TEXT) AS vector): the driver only ever sees text."""

    inherit_cache = True

    def __init__(self, bindvalue) -> None:
        self.bindvalue = bindvalue
        self.type = bindvalue.type


@compiles(_TextToVector)
def _compile(element, compiler, **kw):
    return f"CAST(CAST({compiler.process(element.bindvalue, **kw)} AS TEXT) AS vector)"


ischema_names["vector"] = Vector
