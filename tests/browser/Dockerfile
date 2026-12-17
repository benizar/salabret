FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends chromium chromium-driver python3-selenium && rm -rf /var/lib/apt/lists/*
COPY smoke.py /opt/smoke.py
COPY calada_flow.py /opt/calada_flow.py
USER nobody
ENV HOME=/tmp
CMD ["sh", "-ec", "python3 /opt/smoke.py && python3 /opt/calada_flow.py"]
