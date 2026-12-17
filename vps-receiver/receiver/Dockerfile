FROM python:3.11-alpine
RUN pip install --no-cache-dir flask && \
    adduser -D -u 1000 app && \
    mkdir -p /data/tokens && chown -R app:app /data && \
    rm -f /bin/sh /bin/ash /usr/bin/wget /usr/bin/nc
WORKDIR /app
COPY app.py .
USER app
EXPOSE 8443
CMD ["python","app.py"]
