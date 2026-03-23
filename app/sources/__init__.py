"""
Content source package.

This package provides pluggable collectors for different upstream platforms,
including GitHub, X official API, and X unofficial crawler fallback.
"""

from .base import BaseSource
from .github_source import GitHubSource
from .x_official_source import XOfficialSource
from .x_unofficial_impl import XUnofficialImpl as XUnofficialSource

__all__ = [
    "BaseSource",
    "GitHubSource",
    "XOfficialSource",
    "XUnofficialSource",
]
