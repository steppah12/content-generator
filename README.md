# 📚 AI Content Generator v1.5

## Run Locally

```bash
pkill -f app.py 2>/dev/null
rm -rf ~/Downloads/v15
cd ~/Downloads && unzip content-generator-v1.5.zip
cd v15 && python3 app.py
```
Open: http://localhost:8000

---

## Deploy to Railway (Free Hosting)

Railway runs Python apps for free. Your app will be live at a public URL.

### Step-by-step:

1. Create account at https://railway.app (use GitHub login)

2. Install Railway CLI:
```bash
curl -fsSL https://railway.app/install.sh | sh
```

3. Login:
```bash
railway login
```

4. Go to your app folder:
```bash
cd ~/Downloads/v15
```

5. Initialize and deploy:
```bash
railway init
railway up
```

6. Get your public URL:
```bash
railway domain
```

7. Open the URL in your browser — your app is live!

### Add persistent storage on Railway:
- Go to your project on railway.app
- Click "Add Service" → "Database" → "SQLite" (or use built-in volume)
- Or just use Railway's persistent volume (free 1GB)

---

## API Keys (free)

| API | URL |
|-----|-----|
| Groq (free) | https://console.groq.com |
| Gemini | https://aistudio.google.com |
| Claude | https://console.anthropic.com |

---

## Document sizes
| Type | Size |
|------|------|
| Study Notes | 25+ pages, 10,000+ words |
| Mock Exam | 200+ questions, answer key at END |
| Revision Summary | 15+ pages, full explanations |
| Practice Questions | 150+ questions with full answers |
