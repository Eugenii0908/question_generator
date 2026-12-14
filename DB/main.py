from fastapi import FastAPI, HTTPException, File, UploadFile 
from DB import db
import os
import requests
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter
import json
from fastapi.responses import FileResponse
from pypdf import PdfReader
from io import BytesIO
from docx import Document
from typing import Annotated
from zipfile import BadZipFile
from docx.opc.exceptions import PackageNotFoundError
from lxml.etree import XMLSyntaxError
from pypdf.errors import PyPdfError

class user_data(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="Название набора")
    text: str = Field(..., min_length=10, max_length=15000, description="Материалы")
    num_questions: int = Field(..., ge=1, le=15, description="Количество вопросов")

# Аннотация результата запроса (непустой)
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

class QuestionAnswer(BaseModel):
    question: NonEmptyText
    answer: NonEmptyText

# Создаем приложение
app = FastAPI()    
url_llm = os.getenv("llm_url","http://localhost:8001/responses")

# Интерфейс
@app.get("/")
def read_root():
    return FileResponse("DB/interface.html")
    
# Работа с файлами
@app.post("/files")
def upload_pdf(file: UploadFile = File(...)):
    name = (file.filename or "").lower()
    if not name.endswith((".pdf", ".docx")):
        raise HTTPException(status_code=400, detail="Поддерживаются только файлы PDF и DOCX.",)
    try:
        contents = BytesIO(file.file.read())
        if name.endswith(".pdf"):
            reader = PdfReader(contents)
            parts = (page.extract_text() for page in reader.pages)
        else:
            document = Document(contents)
            parts = (paragraph.text for paragraph in document.paragraphs)

        text = "\n".join(part for part in parts if part).strip()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Не удалось прочитать файл. Проверьте, что он открывается и не повреждён.",) from exc
    if len(text) < 10:
        raise HTTPException(status_code=400, detail="В файле меньше 10 символов текста. Для PDF проверьте наличие текстового слоя.",)
    if len(text) > 15_000:
        raise HTTPException(status_code=400, detail="В файле больше 15 000 символов. Сократите документ и загрузите его снова.",)
    return {"text": text}

# Создание записи в бд
@app.post("/request")
def post(user_request: user_data):
    if db.check_name_exists(user_request.name):
        raise HTTPException(status_code=409, detail="Набор с таким названием уже существует. Введите другое.")
    try:
        r = requests.post(url_llm, json={"text": user_request.text, "num_questions": user_request.num_questions}, timeout=(5, 310))
        r.raise_for_status()
    except requests.exceptions.Timeout as exc:
        raise HTTPException(status_code=504, detail="Истекло время ожидания ответа от LLM-сервиса.",) from exc
    except requests.exceptions.ConnectionError as exc:
        raise HTTPException(status_code=503, detail="Не удалось подключиться к LLM-сервису.",) from exc
    except requests.exceptions.HTTPError as exc:
        status = exc.response.status_code
        if status == 503:
            raise HTTPException(status_code=503, detail="Сервис генерации временно недоступен.",) from exc
        if status == 504:
            raise HTTPException(status_code=504, detail="Истекло время ожидания ответа от модели.",) from exc
        raise HTTPException(status_code=502,detail="Сервис генерации вернул ошибку.",) from exc
    except requests.exceptions.RequestException as exc:
        raise HTTPException(status_code=502, detail="Не удалось получить ответ от LLM-сервиса.",) from exc
    try:    
        llm_data = r.json()
        # Проверяем формат результата
        result_type = Annotated[
        list[QuestionAnswer],
        Field(min_length=user_request.num_questions, max_length=user_request.num_questions),]
        adapter = TypeAdapter(result_type)
        questions = adapter.validate_python(llm_data["response"])
        questions_list = adapter.dump_python(questions, mode="json")
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="Модель вернула некорректный набор вопросов. Повторите попытку.",) from exc
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    request = db.requests_data(name=user_request.name, text=user_request.text, response=questions_list, date=llm_data["response_date"])
    new_request = db.request_insert(request)
    return new_request

# Получение всех записей из бд
@app.get("/request")
def get_all():
    request = db.all_request_get()
    return request

# Получение записи из бд
@app.get("/request/{request_id}")
def get(request_id: int):
    request = db.request_get(request_id)
    return request

# Удаление записи из бд
@app.delete("/request/{request_id}")
def delete(request_id: int):
    success = db.request_delete(request_id)
    if success:
        return {"ok": True, "message": "Набор удален."}