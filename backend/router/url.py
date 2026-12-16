from fastapi import APIRouter, HTTPException, status, Depends,Request, BackgroundTasks
import schema 
from database import get_db, SessionLocal
from sqlalchemy.orm import Session
import string
import hashlib
import models
from fastapi.responses import RedirectResponse
import time
from datetime import datetime, timezone, timedelta
from user_agents import parse
from . import auth
import qrcode
import io
from fastapi.responses import StreamingResponse
from utilis.dependencies import rate_limiter
import redis
import json


reserved_words = ["docs","admin","url","redoc"]


router = APIRouter(
    prefix="/url",
    tags=["urls"]
)

redis_client = redis.Redis(host='localhost',port=6379,db=0,decode_responses=True)


BASE62_ALPHA = string.digits + string.ascii_letters

def url_to_base62_hash (url:str)-> str:

    hasher =  hashlib.md5(url.encode('utf-8'))

    url_int = int(hasher.hexdigest()[:16],16)
    
    arr = []
    base = len(BASE62_ALPHA)
    while url_int > 0:
        url_int , rem = divmod(url_int, base)
        arr.append(BASE62_ALPHA[rem])
    
    return "".join(reversed(arr))

def find_ip_address(request):

    x_forward_for = request.headers.get("x-forwarded-for")
    if x_forward_for:
        client_ip = x_forward_for.split(",")[0].strip()
    elif request.client:
        client_ip = request.client.host
    else:
        client_ip = None
    
    return client_ip

def update_analytics(url_id: int, client_ip: str, ua: str):
    db = SessionLocal()
    try:
        analytic = db.query(models.Analytics).filter(models.Analytics.url_id == url_id).first()
        if analytic:
            analytic.count += 1
            analytic.visitor_ip = client_ip
            analytic.visited_at = datetime.now(timezone.utc)
            analytic.user_agent_info = ua
        else:
            analytic = models.Analytics(
                url_id=url_id,
                count=1,
                visitor_ip=client_ip,
                user_agent_info=ua,
            )
            db.add(analytic)

        db.commit()
    finally:
        db.close()


@router.post("/",status_code=status.HTTP_201_CREATED,dependencies=[Depends(rate_limiter)])
async def create_url(url:schema.Create_Url,request:Request,db:Session = Depends(get_db),current_user : int = Depends(auth.get_current_user) ):
        
    client_ip = find_ip_address(request)
    info = request.headers.get("User-Agent", "")
    user_agent = parse(info)

    ua = ", ".join([
        user_agent.browser.family,
        user_agent.os.family
    ])
    expire = datetime.now(timezone.utc) + timedelta(days=7)

    if url.custom_url:
    
        if url.custom_url.lower() in reserved_words:

            raise HTTPException(status_code=400,detail="Custom url reserved words cant use")

        check_custom_url = db.query(models.URL).filter(models.URL.shorten_url == url.custom_url).first()

        if check_custom_url:
            raise HTTPException(status_code=409,detail="Custom url already exists")

        db_url = models.URL(
            original_url = str(url.org_url),
            shorten_url = url.custom_url,
            user_id = current_user,
            expire_at = expire,
            )

        db.add(db_url)
        db.commit()
        db.refresh(db_url)

        visit = models.Analytics(
            url_id=db_url.id,
            count = 1,
            visitor_ip=client_ip,
            user_agent_info=ua,
        )

        db.add(visit)
        db.commit()
        
        return db_url  


    find_url = db.query(models.URL).filter(models.URL.original_url == str(url.org_url), models.URL.user_id == current_user).first()

    if find_url:
        now = datetime.now(timezone.utc) 

        if find_url.expire_at and find_url.expire_at <= now:
            find_url.expire_at = datetime.now(timezone.utc) + timedelta(days=7)
            db.commit(find_url)
            db.refresh()

        return find_url
    
    
    url_slug = url_to_base62_hash(str(url.org_url))

    if db.query(models.URL).filter(models.URL.shorten_url == url_slug).first():
          url_slug = url_to_base62_hash(str(url.org_url) + str(time.time()) + str(client_ip))
    

    db_url = models.URL(
                original_url = str(url.org_url),
                shorten_url = url_slug,
                user_id = current_user,
                expire_at = expire,
                )
    
    db.add(db_url)
    db.commit()
    db.refresh(db_url)
    
    visit = models.Analytics(
                url_id=db_url.id,
                count = 1,
                visitor_ip=client_ip,
                user_agent_info=ua,
            )
    
    db.add(visit)
    db.commit()

    cache_data = {
        "id": db_url.id,
        "original_url": db_url.original_url,
        "expire_at": db_url.expire_at.isoformat() if db_url.expire_at else None,
    }

    redis_client.setex(db_url.shorten_url, 3600, json.dumps(cache_data))

    return db_url  


@router.get("/")
async def get_all_urls(db:Session=Depends(get_db),current_user : int = Depends(auth.get_current_user)):
    get_url  = db.query(models.URL).filter(models.URL.user_id == current_user).all()

    if not get_url:
        raise HTTPException(status_code=404,detail="Not Found")
    return get_url


@router.get("/{short}",dependencies=[Depends(rate_limiter)])
def get_url(short:str,request: Request,background_tasks:BackgroundTasks,db:Session=Depends(get_db),current_user : int = Depends(auth.get_current_user)):
    
    cached_url = redis_client.get(short)

    client_ip = find_ip_address(request)
    info = request.headers.get("User-Agent", "")
    user_agent = parse(info)

    ua = ", ".join([
        user_agent.browser.family,
        user_agent.os.family
    ])
    
    if cached_url:
        cached_url = json.loads(cached_url)
        expire_url = cached_url.get("expire_at")

        if expire_url:
            expire_dt = datetime.fromisoformat(expire_url)
            now = datetime.now(expire_dt.tzinfo) if expire_dt.tzinfo else datetime.now()
            if expire_dt < now:
                redis_client.delete(short)
                raise HTTPException(status_code=410, detail="URL has expired")

        if cached_url.get("id") is not None:
            background_tasks.add_task(update_analytics, cached_url["id"], client_ip, ua)

        return RedirectResponse(url=cached_url["original_url"], status_code=status.HTTP_307_TEMPORARY_REDIRECT)


    found_url  = db.query(models.URL).filter(models.URL.shorten_url == short, models.URL.user_id == current_user).first()

    if not found_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,detail="Not found")
    
    if found_url.expire_at and datetime.now(timezone.utc) > found_url.expire_at:
        db.delete(found_url)
        db.commit()
        raise HTTPException(status_code=404,detail="Item has been expired")
    

    cache_data = json.dumps({
        "id": found_url.id,
        "original_url": found_url.original_url,
        "expire_at": found_url.expire_at.isoformat() if found_url.expire_at else None
        })
    redis_client.setex(short, 3600, cache_data)


    background_tasks.add_task(update_analytics, found_url.id, client_ip, ua)

    redirect_url = found_url.original_url
    return RedirectResponse(url = redirect_url,status_code=status.HTTP_307_TEMPORARY_REDIRECT)

@router.post("/{short}/qr",dependencies=[Depends(rate_limiter)])
def qr_create(short:str,request:Request,db:Session = Depends(get_db),current_user : int = Depends(auth.get_current_user)):
    found_url = db.query(models.URL).filter(models.URL.shorten_url == short, models.URL.user_id == current_user).first()

    if not found_url:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,detail="Not found")

    full_url = f"{request.base_url}/url/{short}"

    qr = qrcode.QRCode(
        version=1,
        box_size=10,
        border=4
    )
    qr.add_data(full_url)
    qr.make(fit=True)

    img = qr.make_image(fill_color="black",back_color="white")

    buffer = io.BytesIO()
    img.convert("RGBA").save(buffer ,format="PNG")
    buffer.seek(0)

    return StreamingResponse(buffer, media_type="image/png")

@router.delete("/{short_url}")
def delete_url(short_url:str,db:Session=Depends(get_db),current_user : int = Depends(auth.get_current_user)):
    found_url = db.query(models.URL).filter(models.URL.shorten_url == short_url,models.URL.user_id == current_user).filter(
        models.URL.user_id == current_user).first()

    if not found_url:
        raise HTTPException(status_code=404,detail="Not Found")

    db.delete(found_url)
    db.commit()
    redis_client.delete(short_url)
    return {"ok":True}


@router.patch("/{short_url}")
def update_url(short_url:str,url:schema.Update_Url,db:Session=Depends(get_db),current_user : int = Depends(auth.get_current_user)):
    found_url = db.query(models.URL).filter(models.URL.shorten_url == short_url).filter(
        models.URL.user_id == current_user).first()

    if not found_url:
        raise HTTPException(status_code=404,detail="Not Found")
    
    if url.custom_url and url.custom_url != short_url:
        
            if url.custom_url.lower() in reserved_words:
    
                raise HTTPException(status_code=400,detail="Custom url reserved words cant use")
    
            check_custom_url = db.query(models.URL).filter(models.URL.shorten_url == url.custom_url).first()
    
            if check_custom_url:
                raise HTTPException(status_code=409,detail="Custom url already exists")
            
            found_url.shorten_url  =  url.custom_url

            db.commit()
            redis_client.delete(short_url)
    return {"message":"updated"}