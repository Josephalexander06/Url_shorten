from fastapi import APIRouter, HTTPException, status, Depends, Request, BackgroundTasks
import schema 
from database import get_db, SessionLocal
from sqlalchemy.orm import Session
from sqlalchemy import func
import string
import hashlib
import models
from fastapi.responses import RedirectResponse
import time
from datetime import datetime, timezone, timedelta
from typing import Optional
from user_agents import parse
from . import auth
import qrcode
import io
from fastapi.responses import StreamingResponse
from utilis.dependencies import rate_limiter
import redis
import json


reserved_words = ["docs", "admin", "url", "redoc"]


router = APIRouter(
    prefix="/url",
    tags=["urls"]
)

redis_client = redis.Redis(host='localhost', port=6379, db=0, decode_responses=True)


BASE62_ALPHA = string.digits + string.ascii_letters

def url_to_base62_hash(url: str) -> str:
    hasher = hashlib.md5(url.encode('utf-8'))
    url_int = int(hasher.hexdigest()[:16], 16)
    
    arr = []
    base = len(BASE62_ALPHA)
    while url_int > 0:
        url_int, rem = divmod(url_int, base)
        arr.append(BASE62_ALPHA[rem])
    
    return "".join(reversed(arr))

def find_ip_address(request: Request) -> Optional[str]:
    x_forward_for = request.headers.get("x-forwarded-for")
    if x_forward_for:
        client_ip = x_forward_for.split(",")[0].strip()
    elif request.client:
        client_ip = request.client.host
    else:
        client_ip = None
    
    return client_ip

def record_visit(url_id: int, client_ip: Optional[str], ua: Optional[str]):
    """Stores every visit in url_analytics without overwriting previous visits."""
    db = SessionLocal()
    try:
        visit = models.Analytics(
            url_id=url_id,
            visitor_ip=client_ip,
            user_agent_info=ua,
            visited_at=datetime.now(timezone.utc)
        )
        db.add(visit)
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()

# Alias for backwards compatibility
update_analytics = record_visit


@router.post("/", status_code=status.HTTP_201_CREATED, dependencies=[Depends(rate_limiter)])
async def create_url(url: schema.Create_Url, request: Request, db: Session = Depends(get_db), current_user: int = Depends(auth.get_current_user)):
    expire = datetime.now(timezone.utc) + timedelta(days=7)

    if url.custom_url:
        if url.custom_url.lower() in reserved_words:
            raise HTTPException(status_code=400, detail="Custom url reserved words cant use")

        check_custom_url = db.query(models.URL).filter(models.URL.shorten_url == url.custom_url).first()

        if check_custom_url:
            raise HTTPException(status_code=409, detail="Custom url already exists")

        db_url = models.URL(
            original_url=str(url.org_url),
            shorten_url=url.custom_url,
            user_id=current_user,
            expire_at=expire,
        )

        db.add(db_url)
        db.commit()
        db.refresh(db_url)

        cache_data = {
            "id": db_url.id,
            "original_url": db_url.original_url,
            "expire_at": db_url.expire_at.isoformat() if db_url.expire_at else None
        }
        remaining_seconds = int((expire - datetime.now(timezone.utc)).total_seconds())
        ttl = min(3600, remaining_seconds) if remaining_seconds > 0 else 3600
        redis_client.delete(db_url.shorten_url)
        redis_client.setex(db_url.shorten_url, ttl, json.dumps(cache_data))
        
        return db_url  

    find_url = db.query(models.URL).filter(models.URL.original_url == str(url.org_url)).first()

    if find_url:
        found_url = {
            "id": find_url.id,
            "original_url": find_url.original_url,
            "shorten_url": find_url.shorten_url
        }
        return found_url
    
    url_slug = url_to_base62_hash(str(url.org_url))

    if db.query(models.URL).filter(models.URL.shorten_url == url_slug).first():
        client_ip = find_ip_address(request)
        url_slug = url_to_base62_hash(str(url.org_url) + str(time.time()) + str(client_ip))

    db_url = models.URL(
        original_url=str(url.org_url),
        shorten_url=url_slug,
        user_id=current_user,
        expire_at=expire,
    )
    
    db.add(db_url)
    db.commit()
    db.refresh(db_url)

    cache_data = {
        "id": db_url.id,
        "original_url": db_url.original_url,
        "expire_at": db_url.expire_at.isoformat() if db_url.expire_at else None
    }

    remaining_seconds = int((expire - datetime.now(timezone.utc)).total_seconds())
    ttl = min(3600, remaining_seconds) if remaining_seconds > 0 else 3600
    redis_client.setex(db_url.shorten_url, ttl, json.dumps(cache_data))

    return db_url  


@router.get("/")
async def get_all_urls(db: Session = Depends(get_db), current_user: int = Depends(auth.get_current_user)):
    results = (
        db.query(
            models.URL,
            func.count(models.Analytics.id).label("count"),
            func.max(models.Analytics.visited_at).label("access_at")
        )
        .outerjoin(models.Analytics, models.URL.id == models.Analytics.url_id)
        .filter(models.URL.user_id == current_user)
        .group_by(models.URL.id)
        .order_by(models.URL.created_at.desc())
        .all()
    )

    urls = []
    for url_obj, click_count, latest_access in results:
        urls.append({
            "id": url_obj.id,
            "original_url": url_obj.original_url,
            "shorten_url": url_obj.shorten_url,
            "expire_at": url_obj.expire_at,
            "created_at": url_obj.created_at,
            "count": click_count,
            "access_at": latest_access
        })
    return urls


@router.get("/{short}")
def get_url(short: str, request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    cached_url = redis_client.get(short)

    client_ip = find_ip_address(request)
    info = request.headers.get("User-Agent", "")
    user_agent = parse(info)

    ua = ", ".join(filter(None, [
        user_agent.browser.family,
        user_agent.os.family
    ]))
    
    if cached_url and cached_url != "null" and cached_url != b"null":
        try:
            cached_obj = json.loads(cached_url)
        except Exception:
            cached_obj = None
            redis_client.delete(short)

        if cached_obj and isinstance(cached_obj, dict):
            expire_url = cached_obj.get("expire_at")
            url_id = cached_obj.get("id")
            original_url = cached_obj.get("original_url")

            if expire_url:
                try:
                    expire_at = datetime.fromisoformat(expire_url)
                    if expire_at <= datetime.now(timezone.utc):
                        redis_client.delete(short)
                        raise HTTPException(status_code=404, detail="This URL is Expired")
                except ValueError:
                    pass

            if url_id and original_url:
                background_tasks.add_task(record_visit, url_id, client_ip, ua)
                return RedirectResponse(url=original_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    found_url = db.query(models.URL).filter(models.URL.shorten_url == short).first()

    if not found_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    
    if found_url.expire_at:
        exp = found_url.expire_at
        if datetime.now(timezone.utc) > exp:
            redis_client.delete(short)
            raise HTTPException(status_code=404, detail="Item has been expired")

    now_utc = datetime.now(timezone.utc)
    ttl = 3600
    if found_url.expire_at:
        exp = found_url.expire_at
        remaining = int((exp - now_utc).total_seconds())
        if remaining > 0:
            ttl = min(3600, remaining)

    cache_data = {
        "id": found_url.id,
        "original_url": found_url.original_url,
        "expire_at": (
            found_url.expire_at.isoformat()
            if found_url.expire_at else None
        )
    }

    redis_client.setex(short, ttl, json.dumps(cache_data))

    background_tasks.add_task(record_visit, found_url.id, client_ip, ua)

    return RedirectResponse(url=found_url.original_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@router.post("/{short}/qr", dependencies=[Depends(rate_limiter)])
def qr_create(short: str, request: Request, db: Session = Depends(get_db)):
    found_url = db.query(models.URL).filter(models.URL.shorten_url == short).first()

    if not found_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    full_url = f"{str(request.base_url).rstrip('/')}/url/{short}"

    qr = qrcode.QRCode(
        version=1,
        box_size=10,
        border=4
    )
    qr.add_data(full_url)
    qr.make(fit=True)

    img = qr.make_image(fill_color="black", back_color="white")

    buffer = io.BytesIO()
    img.convert("RGBA").save(buffer, format="PNG")
    buffer.seek(0)

    return StreamingResponse(buffer, media_type="image/png")


@router.delete("/{short_url}")
def delete_url(short_url: str, db: Session = Depends(get_db), current_user: int = Depends(auth.get_current_user)):
    found_url = db.query(models.URL).filter(models.URL.shorten_url == short_url).filter(
        models.URL.user_id == current_user).first()

    if not found_url:
        raise HTTPException(status_code=404, detail="Not Found")

    db.delete(found_url)
    db.commit()
    redis_client.delete(short_url)
    return {"ok": True}


@router.patch("/{short_url}")
def update_url(short_url: str, url: schema.Update_Url, db: Session = Depends(get_db), current_user: int = Depends(auth.get_current_user)):
    found_url = db.query(models.URL).filter(models.URL.shorten_url == short_url).filter(
        models.URL.user_id == current_user).first()

    if not found_url:
        raise HTTPException(status_code=404, detail="Not Found")
    
    if url.custom_url and url.custom_url != short_url:
        if url.custom_url.lower() in reserved_words:
            raise HTTPException(status_code=400, detail="Custom url reserved words cant use")

        check_custom_url = db.query(models.URL).filter(models.URL.shorten_url == url.custom_url).first()

        if check_custom_url:
            raise HTTPException(status_code=409, detail="Custom url already exists")
        
        old_short = found_url.shorten_url
        found_url.shorten_url = url.custom_url

        db.commit()
        # Invalidate old slug and new slug in cache
        redis_client.delete(old_short)
        redis_client.delete(url.custom_url)

    return {"message": "updated"}