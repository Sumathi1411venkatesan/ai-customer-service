# One image for all four services; docker-compose / OpenShift choose the command.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 DATA_DIR=/data HOME=/tmp STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# OpenShift runs containers with a random user ID in group 0: give group 0 the same rights as the owner
RUN mkdir -p /data /app/knowledge/index && chgrp -R 0 /app /data && chmod -R g=u /app /data
USER 1001
EXPOSE 8100 8501 8502 8503
CMD ["sh", "start.sh", "bank"]
