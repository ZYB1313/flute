"""Server-side SQL function handles used by the search layer.

The functions themselves are created by the Alembic migration
``0002_extensions_and_search`` (batch 4). This module only exposes typed
SQLAlchemy handles so services can call them from the ORM instead of
writing raw SQL strings, which keeps every query parameterised.

Why bigram: PostgreSQL's default text search config tokenises on
whitespace and punctuation, which produces a single opaque token for a
Chinese sentence. Splitting CJK runs into overlapping 2-character grams
makes them individually matchable, so ``to_tsvector`` + a GIN index can
serve Chinese full-text search without the ``zhparser`` extension (which
would require building a custom PostgreSQL image).
"""

from __future__ import annotations

from typing import Any, Final

from sqlalchemy import String, func
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.functions import GenericFunction

__all__ = [
    "FUNC_BIGRAM_TOKENIZE",
    "FUNC_SEARCH_VECTOR",
    "TS_CONFIG",
    "BigramTokenize",
    "SearchVectorFor",
    "bigram_tokenize",
    "similarity",
    "ts_headline",
    "ts_rank",
    "websearch_to_tsquery",
]

FUNC_BIGRAM_TOKENIZE: Final[str] = "kb_bigram_tokenize"
FUNC_SEARCH_VECTOR: Final[str] = "kb_search_vector"
# "simple" rather than "english": the english config applies Porter
# stemming and drops stopwords, both of which are wrong for CJK text and
# would silently discard single-character Chinese grams.
TS_CONFIG: Final[str] = "simple"


class BigramTokenize(GenericFunction[Any]):
    """Handle for the ``kb_bigram_tokenize(text)`` SQL function.

    Registered under its SQL name so ``select(bigram_tokenize(col))``
    renders as ``kb_bigram_tokenize(col)``.
    """

    name = FUNC_BIGRAM_TOKENIZE
    type = String()
    inherit_cache = True


class SearchVectorFor(GenericFunction[Any]):
    """Handle for ``kb_search_vector(title, body)``.

    Returns a ``tsvector``. Declared as String at the Python level because
    SQLAlchemy has no native tsvector type and the value is never
    inspected in Python -- it is only compared against a tsquery.
    """

    name = FUNC_SEARCH_VECTOR
    type = String()
    inherit_cache = True


def bigram_tokenize(column: ColumnElement[Any]) -> BigramTokenize:
    """Wrap a column in the bigram tokenizer call.

    Args:
        column: SQL expression producing text.

    Returns:
        BigramTokenize: callable SQL element.
    """
    return BigramTokenize(column)


def similarity(left: ColumnElement[Any], right: ColumnElement[Any]) -> ColumnElement[Any]:
    """pg_trgm similarity score between two text expressions.

    Args:
        left: SQL expression.
        right: SQL expression.

    Returns:
        ColumnElement[Any]: ``similarity(a, b)``, a float in [0, 1].
    """
    return func.similarity(left, right)


def ts_headline(*args: Any) -> ColumnElement[Any]:
    """Generate a marked-up snippet for a search result.

    Args:
        *args: text search config, document text, tsquery, and an option
            string such as ``"StartSel=<mark>,StopSel=</mark>"``.

    Returns:
        ColumnElement[Any]: ``ts_headline(...)``.
    """
    return func.ts_headline(*args)


def ts_rank(vector: ColumnElement[Any], query: ColumnElement[Any]) -> ColumnElement[Any]:
    """Relevance rank of a tsvector against a tsquery.

    Args:
        vector: the document's tsvector.
        query: the search tsquery.

    Returns:
        ColumnElement[Any]: ``ts_rank(...)`` float.
    """
    return func.ts_rank(vector, query)


def websearch_to_tsquery(config: str, text: Any) -> ColumnElement[Any]:
    """Build a tsquery from user input using PostgreSQL's websearch syntax.

    ``websearch_to_tsquery`` never raises on malformed input, unlike
    ``to_tsquery`` -- essential because the argument comes straight from a
    search box. An unbalanced quote would otherwise produce a 500.

    Args:
        config: text search config name, normally :data:`TS_CONFIG`.
        text: user-supplied query string, bound as a parameter.

    Returns:
        ColumnElement[Any]: a tsquery expression.
    """
    return func.websearch_to_tsquery(config, text)
