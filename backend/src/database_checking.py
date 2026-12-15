from sqlmodel import SQLModel
from src.models import *

print(SQLModel.metadata.tables.keys())