from database import Base
from sqlalchemy import Column,Integer,String,TIMESTAMP,text,ForeignKey
from sqlalchemy.orm import relationship


class URL(Base):
    __tablename__ = "urls"

    id = Column(Integer,primary_key=True,nullable=False)
    original_url = Column(String,nullable=False)
    shorten_url = Column(String,nullable=False,unique=True,index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    expire_at = Column(TIMESTAMP(timezone=True))
    created_at = Column(TIMESTAMP(timezone=True),server_default=text('now()'))

    user = relationship("User",back_populates="urls")
    visits = relationship("Analytics", back_populates="url", cascade="all, delete-orphan")


class User(Base):
    __tablename__ = "users"
    id = Column(Integer,primary_key=True,nullable=False)
    email = Column(String,nullable=False,unique=True,index=True)
    password = Column(String,nullable=False)
    created_at = Column(TIMESTAMP(timezone=True),server_default=text('now()'))


    urls = relationship("URL",back_populates="user")

class Analytics(Base):
    __tablename__ = "url_analytics"
    id = Column(Integer,primary_key=True,nullable=False)
    url_id = Column(Integer,ForeignKey("urls.id", ondelete="CASCADE"),nullable=False,index=True)
    visitor_ip = Column(String,nullable=True)
    user_agent_info = Column(String,nullable=True)
    visited_at = Column(TIMESTAMP(timezone=True),server_default=text("now()"))
    count = Column(Integer,default='0',nullable=False)
    url = relationship("URL",back_populates="visits")
