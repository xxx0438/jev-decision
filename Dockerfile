# Inquiry Intelligence 容器镜像模板
# 注意：本机未安装 Docker，此文件尚未执行 docker build 验证。
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000

WORKDIR /srv/inquiry-intelligence

COPY pyproject.toml README.md requirements.lock.txt ./
COPY jev ./jev
COPY app ./app

# 按锁文件安装固定版本依赖，再以不解析依赖的方式安装本项目
RUN pip install --no-cache-dir -r requirements.lock.txt \
    && pip install --no-cache-dir --no-deps .

# 以非 root 用户运行
RUN useradd --create-home --uid 10001 appuser && mkdir -p data && chown -R appuser /srv/inquiry-intelligence
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3).status == 200 else 1)"

# 密钥通过运行时环境变量 / env_file 注入，不写入镜像
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${APP_PORT:-8000}"]
