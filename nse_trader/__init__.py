"""NSE intraday trading agent: deterministic Python core.

Claude Code orchestrates; this package computes. See SYSTEM_CAPABILITIES.md.
"""

__version__ = "0.10.0"

# Generic client name for HTTP requests (no personal data). Verified live
# 2026-12-03: Upstox's Cloudflare edge blocks urllib's default User-Agent.
USER_AGENT = "nse-trader/0.3"
