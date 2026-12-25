FROM python:3.12-slim
WORKDIR /app
COPY . .
ENV WEB_HOST=0.0.0.0
# 平台会注入 PORT；本地 docker run 用 -p 8000:8000
EXPOSE 8000
CMD ["python", "web_server.py"]
