FROM python:3.12.12-slim-bookworm
# Same exchange layout and user as bugclone/browser-runner: /in root-owned, /out owned by 10001.
RUN mkdir -p /in /out/artifacts && chmod 0755 /in && chown -R 10001:10001 /out && chmod 0750 /out /out/artifacts
COPY fake_browser.py /opt/fake_browser.py
USER 10001:10001
ENTRYPOINT ["python", "/opt/fake_browser.py"]
CMD ["--plan", "/in/ui-plan.json", "--out", "/out/ui-result.json"]
