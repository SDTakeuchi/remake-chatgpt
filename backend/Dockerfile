# StrEnum と固定された依存パッケージに対応する Python を使用
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py chat.py main.py schemas.py sessions.py ./

EXPOSE 3001
ENV PORT=3001

# 設定は docker-compose で /app/config にマウントし CONFIG_PATH を渡す
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "3001"]
