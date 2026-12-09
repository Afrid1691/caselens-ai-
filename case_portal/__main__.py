"""Run the portal locally:  python -m case_portal  (http://127.0.0.1:8000)"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run("case_portal.api:app", host="127.0.0.1", port=8000, reload=False)
