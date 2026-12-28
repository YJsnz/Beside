"""Production entry point without request URLs or query strings in access logs."""
import os

import uvicorn


if __name__ == "__main__":
    uvicorn.run("app.main:app", host=os.environ.get("BESIDE_HOST", "127.0.0.1"),
                port=int(os.environ.get("BESIDE_PORT", "8000")), access_log=False)
