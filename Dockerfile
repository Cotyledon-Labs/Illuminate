FROM python:3.12-slim

# ipmitool reads the BMC sensors. pciutils gives lspci, which names the GPUs. openssl makes the self-signed certificate.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ipmitool openssl pciutils \
    && rm -rf /var/lib/apt/lists/*

# Debian's pci.ids is months old and lacks new cards (Navi 48 shows as "Device 7551"). Take the current one;
# keep Debian's copy when the download fails.
RUN python -c "import urllib.request; urllib.request.urlretrieve('https://pci-ids.ucw.cz/v2.2/pci.ids', '/tmp/pci.ids')" \
    && [ "$(wc -l < /tmp/pci.ids)" -gt 30000 ] && mv /tmp/pci.ids /usr/share/misc/pci.ids || true

WORKDIR /app
COPY illuminate ./illuminate

# 0.0.0.0 so a published port works. compose.yaml sets BIND for host networking.
ENV BIND=0.0.0.0 PORT=8001 DB=/var/lib/illuminate/history.db
VOLUME /var/lib/illuminate
EXPOSE 8001

# bash opens the connection itself, because a Python start every 30 s costs more CPU time than the check.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/$PORT && printf 'GET /healthz HTTP/1.0\\r\\n\\r\\n' >&3 && read -r -t 4 line <&3 && [[ $line == *' 200 '* ]]"]

CMD ["python", "-m", "illuminate"]
