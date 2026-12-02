from fastapi import FastAPI

app = FastAPI(title="Jira Analytics")

@app.get("/health")
def health():
    return {"status": "ok"}  
