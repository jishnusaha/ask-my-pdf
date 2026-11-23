# 1. Base image: Debian Linux with Python 3.13 already installed.
FROM python:3.13-slim

# 2. AWS Lambda Web Adapter: translates Lambda events into normal HTTP
#    requests to gunicorn, and streams the response back.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter

# 3. Settings for Python, uv and the adapter.
ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    AWS_LWA_INVOKE_MODE=response_stream \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# 4. Dependencies first, so this slow step is cached while only code changes.
#    uv and its download cache are mounted for this step only, so neither
#    ends up in the image.
COPY pyproject.toml uv.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.9.15,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

# 5. Then the application code.
COPY . .

# 6. Copy every app's static files (admin CSS/JS) into /app/staticfiles,
#    where WhiteNoise serves them. Settings refuse to load without these
#    values; the dummies exist only for this one command.
RUN SECRET_KEY=build POSTGRES_DB=x POSTGRES_USER=x POSTGRES_PASSWORD=x \
    POSTGRES_HOST=x POSTGRES_PORT=5432 \
    python manage.py collectstatic --noinput

# 7. Start the app. The adapter sends requests to port 8080.
#    --timeout 0: Lambda freezes the environment between requests, so the
#    worker cannot send its heartbeat, and after a thaw gunicorn would kill
#    a healthy worker. Lambda's function timeout (120 s) stops hung requests.
EXPOSE 8080
CMD ["gunicorn", "config.wsgi", "--bind", "0.0.0.0:8080", "--workers", "1", "--timeout", "0", "--no-control-socket"]
