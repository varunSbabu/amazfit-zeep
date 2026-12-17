FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY zepp_mcp ./zepp_mcp
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 app
USER app

# Settings come from the host's environment. See docs/remote.md.
CMD ["/app/.venv/bin/zepp-mcp-remote"]
