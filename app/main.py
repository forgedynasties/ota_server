import logging
from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from app.auth import require_admin
from app.routes import login, poll, update, admin

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(), # Logs to console
        logging.FileHandler("server.log") # Logs to a file
    ]
)

logger = logging.getLogger(__name__)

app = FastAPI(title="OTA Update Server")

@app.on_event("startup")
async def startup_event():
    logger.info("OTA Server starting up...")

@app.get("/", include_in_schema=False)
def index():
    return RedirectResponse("/admin/dashboard")

app.mount("/static", StaticFiles(directory="static"), name="static")

app.include_router(poll.router, prefix="/device")
app.include_router(update.router, prefix="/device")
app.include_router(login.router, prefix="/admin")
app.include_router(admin.router, prefix="/admin", dependencies=[Depends(require_admin)])
