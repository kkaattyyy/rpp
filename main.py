import asyncio
import json
import logging
import sys
import time

from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from prometheus_client import (
    Counter,
    Gauge,
    Histogram,
    CONTENT_TYPE_LATEST,
    generate_latest,
)


# 1. Настройка структурного логирования
class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
            "order_id": getattr(record, "order_id", None),
        }

        return json.dumps(payload, ensure_ascii=False)


logger = logging.getLogger("app")
logger.setLevel(logging.INFO)
logger.handlers.clear()

handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())

logger.addHandler(handler)
logger.propagate = False


# 2. Создание приложения
app = FastAPI(
    title="Coffee Shop API",
    description="Сервис заказов кофейни",
    version="1.0.0",
)


# 3. Ассортимент и хранение заказов
PRICES = {
    "espresso": 150,
    "cappuccino": 220,
    "tea": 120,
}

orders = {}


# 4. Модель входных данных
class OrderInput(BaseModel):
    drink: Literal["espresso", "cappuccino", "tea"]
    quantity: int = Field(ge=1, le=10, strict=True)


# 5. Метрики Prometheus
HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Количество обработанных HTTP-запросов",
    ["method", "path", "status"],
)

HTTP_REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "Длительность обработки HTTP-запросов",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2.5, 5),
)

ORDERS_CREATED_TOTAL = Counter(
    "orders_created_total",
    "Количество созданных заказов",
    ["drink"],
)

ORDERS_IN_PROGRESS = Gauge(
    "orders_in_progress",
    "Количество заказов в процессе выполнения",
)


# Инициализация временных рядов
for drink in PRICES:
    ORDERS_CREATED_TOTAL.labels(drink=drink)

for path, statuses in [
    ("/orders", [201, 422, 500]),
    ("/orders/{order_id}/complete", [200, 404, 409, 500]),
]:
    HTTP_REQUEST_DURATION.labels(method="POST", path=path)

    for status in statuses:
        HTTP_REQUESTS_TOTAL.labels(
            method="POST",
            path=path,
            status=str(status),
        )


# 6. Middleware для сбора HTTP-метрик
EXCLUDED_PATHS = {"/metrics", "/health"}


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    if request.url.path in EXCLUDED_PATHS:
        return await call_next(request)

    start = time.perf_counter()
    status_code = 500

    try:
        response = await call_next(request)
        status_code = response.status_code
        return response

    finally:
        duration = time.perf_counter() - start

        route = request.scope.get("route")
        path = route.path if route is not None else "unmatched"

        HTTP_REQUESTS_TOTAL.labels(
            method=request.method,
            path=path,
            status=str(status_code),
        ).inc()

        HTTP_REQUEST_DURATION.labels(
            method=request.method,
            path=path,
        ).observe(duration)


# 7. Создание заказа
@app.post("/orders", status_code=201)
async def create_order(data: OrderInput):
    order_id = str(uuid4())

    # Имитация успешной оплаты в течение 200 мс
    await asyncio.sleep(0.2)

    total = PRICES[data.drink] * data.quantity

    order = {
        "id": order_id,
        "drink": data.drink,
        "quantity": data.quantity,
        "total": total,
        "status": "in_progress",
    }

    orders[order_id] = order

    ORDERS_CREATED_TOTAL.labels(drink=data.drink).inc()
    ORDERS_IN_PROGRESS.inc()

    logger.info(
        "order_created",
        extra={"order_id": order_id},
    )

    return order


# 8. Завершение заказа
@app.post("/orders/{order_id}/complete")
async def complete_order(order_id: str):
    order = orders.get(order_id)

    if order is None:
        raise HTTPException(
            status_code=404,
            detail="Заказ не найден",
        )

    if order["status"] == "completed":
        raise HTTPException(
            status_code=409,
            detail="Заказ уже выполнен",
        )

    order["status"] = "completed"

    ORDERS_IN_PROGRESS.dec()

    logger.info(
        "order_completed",
        extra={"order_id": order_id},
    )

    return order


# 9. Проверка работоспособности
@app.get("/health")
async def health():
    return {"status": "ok"}


# 10. Предоставление метрик Prometheus
@app.get("/metrics")
def metrics():
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST,
    )