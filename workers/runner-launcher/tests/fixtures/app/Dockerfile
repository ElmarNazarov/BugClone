FROM python:3.12.12-slim-bookworm
COPY . /app/
# T-31: the launcher must strip VCS data, env files and key material from the build context.
RUN ["python", "-c", "import os, sys; bad = [p for p in ('.env', '.env.local', '.git', 'id_rsa', 'server.pem') if os.path.lexists('/app/' + p)]; sys.exit(f'secret files in build context: {bad}' if bad else 0)"]
USER 10002:10002
EXPOSE 8080
CMD ["python", "-u", "/app/server.py"]
