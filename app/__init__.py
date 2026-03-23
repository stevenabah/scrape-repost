"""
Application package for the automated content pipeline.

This package contains modules for:
- configuration loading
- source fetching (GitHub / X official API / X unofficial crawler)
- content processing and ranking
- WeChat draft publishing
- scheduling and Git automation
"""

__all__ = [
    "config",
    "logger",
    "models",
]
