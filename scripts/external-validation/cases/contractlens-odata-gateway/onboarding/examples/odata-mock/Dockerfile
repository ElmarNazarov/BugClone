# Container for the fixture gateway, written by the BugClone external-validation run (not upstream).
FROM python:3.12.12-slim-bookworm
RUN useradd --uid 10001 --create-home app
WORKDIR /srv/odata-mock
COPY schemas ./schemas
COPY gateway ./gateway
USER 10001
ENV GATEWAY_HOST=0.0.0.0
EXPOSE 8099
CMD ["python", "gateway/gateway.py", "--port", "8099"]
