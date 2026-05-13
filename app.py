#!/usr/bin/env python3
"""
📚 AI Content Generator v1.5
Railway-deployable · Token tracking · Professional documents
"""

import os, sys, re, time, sqlite3, json, webbrowser
from datetime import datetime
from pathlib import Path

# ── Bootstrap venv (local only, skipped on Railway) ──────────────────────────
VENV = Path(__file__).parent / ".venv"

def in_venv():
    return sys.prefix != sys.base_prefix

def bootstrap():
    if os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("PORT"):
        return  # on Railway — packages installed via requirements.txt
    if in_venv():
        try:
            import fastapi, uvicorn, anthropic, google.genai, groq, docx, reportlab
        except ImportError:
            import subprocess
            subprocess.check_call([sys.executable, "-m", "pip", "install",
                "fastapi", "uvicorn[standard]", "anthropic", "google-genai",
                "groq", "python-docx", "reportlab", "-q"])
            os.execv(sys.executable, [sys.executable] + sys.argv)
        return
    if not VENV.exists():
        print("📦 Creating virtual environment...")
        import subprocess
        subprocess.check_call([sys.executable, "-m", "venv", str(VENV)])
    pip = str(VENV / "bin" / "pip")
    py  = str(VENV / "bin" / "python")
    print("📦 Installing packages (one-time ~60 seconds)...")
    import subprocess
    subprocess.check_call([pip, "install",
        "fastapi", "uvicorn[standard]", "anthropic", "google-genai",
        "groq", "python-docx", "reportlab", "-q"])
    print("✓ Done\n")
    os.execv(py, [py] + sys.argv)

bootstrap()

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from pydantic import BaseModel
from contextlib import asynccontextmanager
import uvicorn

# ── Database ──────────────────────────────────────────────────────────────────
DATA_DIR = Path(__file__).parent / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = str(DATA_DIR / "app.db")

def get_db():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    c = get_db()
    c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
    c.execute("""CREATE TABLE IF NOT EXISTS documents(
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        subject    TEXT,
        difficulty TEXT,
        doc_type   TEXT,
        title      TEXT,
        content    TEXT,
        file_path  TEXT,
        api_used   TEXT,
        tokens     INTEGER DEFAULT 0,
        words      INTEGER DEFAULT 0,
        created_at TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS token_usage(
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        api_name   TEXT,
        tokens     INTEGER,
        created_at TEXT
    )""")
    c.commit(); c.close()

def db_get(key, default=""):
    c = get_db()
    r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    c.close()
    return r["value"] if r else default

def db_set(key, value):
    c = get_db()
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, value))
    c.commit(); c.close()

def get_keys():
    return {
        "claude": db_get("claude_key"),
        "gemini": db_get("gemini_key"),
        "groq":   db_get("groq_key"),
    }

def any_key():
    return any(get_keys().values())

def log_tokens(api, tokens):
    c = get_db()
    c.execute("INSERT INTO token_usage(api_name,tokens,created_at) VALUES(?,?,?)",
              (api, tokens, datetime.now().isoformat()))
    c.commit(); c.close()

def get_token_stats():
    c = get_db()
    rows = c.execute("""
        SELECT api_name, SUM(tokens) as total
        FROM token_usage GROUP BY api_name
    """).fetchall()
    c.close()
    return {r["api_name"]: r["total"] for r in rows}

# ── Token limits per API (approximate) ───────────────────────────────────────
TOKEN_LIMITS = {
    "claude": 200_000,   # per minute context window shown as reference
    "gemini": 1_000_000,
    "groq":   500_000,   # free tier monthly approx
}

# ── AI Callers ─────────────────────────────────────────────────────────────
async def call_claude(prompt, key):
    from anthropic import Anthropic
    t = time.time()
    r = Anthropic(api_key=key).messages.create(
        model="claude-3-5-sonnet-20241022", max_tokens=8000,
        messages=[{"role": "user", "content": prompt}])
    txt = r.content[0].text
    tok = r.usage.input_tokens + r.usage.output_tokens
    return txt, tok, time.time() - t

async def call_gemini(prompt, key):
    import google.genai as g
    t = time.time()
    r = g.Client(api_key=key).models.generate_content(
        model="gemini-2.0-flash", contents=prompt)
    txt = r.text
    tok = len(prompt.split()) + len(txt.split())
    return txt, tok, time.time() - t

async def call_groq(prompt, key):
    from groq import Groq
    t = time.time()
    r = Groq(api_key=key).chat.completions.create(
        model="llama-3.3-70b-versatile", max_tokens=8000,
        messages=[{"role": "user", "content": prompt}])
    txt = r.choices[0].message.content
    tok = r.usage.prompt_tokens + r.usage.completion_tokens
    return txt, tok, time.time() - t

async def run_ai(prompt, prefer="groq"):
    keys = get_keys()
    avail = [a for a in ["claude", "gemini", "groq"] if keys.get(a)]
    if not avail:
        raise HTTPException(400, "No API keys configured. Add them in API Keys.")
    order = [prefer] + [a for a in avail if a != prefer] if prefer in avail else avail
    last = ""
    for api in order:
        try:
            if api == "claude":
                t, tok, dur = await call_claude(prompt, keys["claude"])
            elif api == "gemini":
                t, tok, dur = await call_gemini(prompt, keys["gemini"])
            else:
                t, tok, dur = await call_groq(prompt, keys["groq"])
            log_tokens(api, tok)
            return t, tok, dur, api
        except HTTPException:
            raise
        except Exception as e:
            last = str(e); print(f"  ⚠  {api}: {e}"); continue
    raise HTTPException(500, f"All APIs failed: {last}")

# ── Content cleaning ──────────────────────────────────────────────────────────
def clean(text):
    text = re.sub(r'[★✦✧✩✪✫✬✭✮✯✰✱✲✳✴✵✶✷✸✹✺✻✼✽✾✿]', '', text)
    text = re.sub(r'^(#{1,4}\s*)[\U0001F300-\U0001FFFF\u2600-\u27BF]+\s*',
                  r'\1', text, flags=re.MULTILINE)
    text = re.sub(
        r'^\d+\.\s+(?:Understand|Know|Learn|Study|Review|Familiarize yourself with|Be aware of)\s+\S[^\n]{0,120}$',
        '', text, flags=re.MULTILINE | re.IGNORECASE)
    text = re.sub(r'\n{4,}', '\n\n\n', text)
    return text.strip()

# ── Subjects & prompts ────────────────────────────────────────────────────────
SUBJECTS = ["Law", "Nursing", "Cybersecurity", "Business & Finance", "Psychology"]
DOC_LABELS = {
    "notes":      "Comprehensive Study Notes",
    "exam":       "Mock Examination",
    "summary":    "Revision Summary",
    "practice_q": "Practice Question Bank",
}
LEVEL = {
    "Beginner":     "introductory — clear language, simple examples, foundational concepts",
    "Intermediate": "university level — technical depth, case studies, applied theory",
    "Advanced":     "postgraduate — research perspectives, critical analysis, complex scenarios",
}
MIN_WORDS = {"notes": 7000, "exam": 6000, "summary": 5000, "practice_q": 5000}

def prompt_notes(s, d):
    return f"""You are a senior academic textbook author. Write COMPLETE, DETAILED study notes.
Subject: {s} | Level: {d} — {LEVEL[d]}
Target: minimum 10,000 words. Every section written in full.

RULES:
- Write every section completely — no truncation
- Full paragraphs of explanation with real examples
- Academic language throughout
- No star symbols (★ ✦) anywhere
- No checklist items like "Understand X" — instead EXPLAIN X

# {s} — Comprehensive Study Notes ({d} Level)

## 1. Introduction and Historical Context
[4 full paragraphs: what the subject is, historical development, why it matters, current scope]

## 2. Foundational Principles
[10 core principles. Each: name, 3-sentence explanation, real example, significance]

## 3. Key Theories and Frameworks
[8 theories. Each: name, developer, year, core argument in 4 sentences, application, critique]

## 4. Major Topic Areas

### 4.1 [Topic 1 — write the actual topic name for {s}]
[4 full paragraphs of content]
### 4.2 [Topic 2]
[4 full paragraphs]
### 4.3 [Topic 3]
[4 full paragraphs]
### 4.4 [Topic 4]
[4 full paragraphs]
### 4.5 [Topic 5]
[4 full paragraphs]
### 4.6 [Topic 6]
[4 full paragraphs]
### 4.7 [Topic 7]
[4 full paragraphs]
### 4.8 [Topic 8]
[4 full paragraphs]

## 5. Case Studies and Practical Applications
[5 case studies. Each: background, events, analysis, lessons — 4 paragraphs each]

## 6. Current Debates and Controversies
[4 debates. Each: state both sides clearly, evidence, assessment — 3 paragraphs each]

## 7. Research and Evidence Base
[5 landmark studies: what was studied, methodology, findings, significance]

## 8. Professional Practice and Ethics
[3 paragraphs on standards, ethics, real dilemmas in {s}]

## 9. Emerging Trends
[5 developments shaping the future of {s} — 2 paragraphs each]

## 10. Glossary of Key Terms
[50 terms. Each: 2-3 sentence definition with context and example]

## 11. Summary — Key Points
[40 bullet points, each a complete sentence stating a specific important fact]

## 12. Review Questions
[25 questions: definitions, application, analysis, essay — numbered 1-25]

Write EVERY section in full. Do not abbreviate."""

def prompt_exam(s, d):
    return f"""You are a senior university examiner. Create a COMPLETE mock examination.
Subject: {s} | Level: {d} — {LEVEL[d]}
Target: minimum 200 questions. Answer key at the END only — not after each question.

RULES:
- ALL answers collected in Answer Key section at the END
- No answers next to questions
- No star symbols anywhere
- Write all 200+ questions in full

═══════════════════════════════════════════════════════
{s.upper()} — MOCK EXAMINATION PAPER ({d.upper()} LEVEL)
Time Allowed: 3 Hours | Total: 300 marks
═══════════════════════════════════════════════════════

INSTRUCTIONS: Attempt ALL questions in all sections.

---

## SECTION A — MULTIPLE CHOICE (100 questions × 1 mark = 100 marks)
Select ONE best answer (A, B, C or D). Answers in key at end.

Q1. [Question]?
A) [Option]  B) [Option]  C) [Option]  D) [Option]

Q2. [Question]?
A) [Option]  B) [Option]  C) [Option]  D) [Option]

[Continue Q3–Q100 covering ALL topics of {s}. No answers here.]

---

## SECTION B — TRUE OR FALSE (50 questions × 1 mark = 50 marks)
Write TRUE or FALSE only. Answers in key at end.

B1. [Statement]
B2. [Statement]
[Continue B3–B50]

---

## SECTION C — SHORT ANSWER (30 questions × 2 marks = 60 marks)
Answer in 3-5 sentences. Model answers in key at end.

C1. [Question]
C2. [Question]
[Continue C3–C30]

---

## SECTION D — STRUCTURED QUESTIONS (10 questions × 5 marks = 50 marks)
Detailed paragraph responses. Rubrics in key at end.

D1. [Question]
[Continue D2–D10]

---

## SECTION E — ESSAY QUESTIONS (Choose 3 of 5 × 8 marks = 40 marks)

E1. [Essay question]
E2. [Essay question]
E3. [Essay question]
E4. [Essay question]
E5. [Essay question]

---

═══════════════════════════════════════════════════════
COMPLETE ANSWER KEY — EXAMINER USE ONLY
═══════════════════════════════════════════════════════

## SECTION A ANSWERS (Q1–Q100)
Q1. Correct: [Letter] — [2-sentence explanation]
Q2. Correct: [Letter] — [2-sentence explanation]
[ALL 100 answers]

## SECTION B ANSWERS (B1–B50)
B1. [TRUE/FALSE] — [2-sentence justification]
[ALL 50 answers]

## SECTION C MODEL ANSWERS (C1–C30)
C1. [Full model answer]
[ALL 30 answers]

## SECTION D RUBRICS (D1–D10)
D1. Mark scheme: [key points and marks]
[ALL 10 rubrics]

## SECTION E CRITERIA (E1–E5)
E1. Band A (7-8): [description] | Band B (5-6): [description] | Key points: [list]
[ALL 5 essays]

Write ALL 200+ questions and ALL answers. Do not skip any."""

def prompt_summary(s, d):
    return f"""You are a senior academic writer. Write a DETAILED revision document.
Subject: {s} | Level: {d} — {LEVEL[d]}
Target: minimum 8,000 words. Real written content — not checklists.

CRITICAL RULE: Write full explanations for everything.
Do NOT write "Understand X" or "Know Y" — instead EXPLAIN X and Y completely.
No star symbols anywhere.

# {s} — Complete Revision Summary ({d} Level)

## 1. Subject Overview
[4 paragraphs: what {s} is, history, importance, scope at {d} level]

## 2. Core Concepts — Fully Explained
[For each of 20 core concepts in {s}:
**[Concept Name]**
[3-4 sentences: what it is, how it works, why it matters, real example]]

## 3. Key Theories and Models
[For each of 8 theories:
**[Name]** — [Developer], [Year]
[4 sentences: core idea, development, application to {s}, limitations]]

## 4. Major Topics — Deep Explanations
### [Topic 1]
[3 full paragraphs]
### [Topic 2]
[3 full paragraphs]
### [Topic 3]
[3 full paragraphs]
### [Topic 4]
[3 full paragraphs]
### [Topic 5]
[3 full paragraphs]
### [Topic 6]
[3 full paragraphs]
### [Topic 7]
[3 full paragraphs]
### [Topic 8]
[3 full paragraphs]

## 5. Comparison Tables
[6 tables comparing related concepts. Each: title, headers, 5+ rows of real data]

## 6. Complete Glossary — 50 Terms
[**Term** — 2-3 sentence definition with context and example]

## 7. Common Mistakes — 15 Entries
[Mistake: [wrong thinking] | Why wrong: [correct explanation] | Remember: [hook]]

## 8. Exam Technique
[3 paragraphs: structuring answers, question types, time management]

## 9. Quick Reference — 50 Key Facts
[50 bullet points — each a complete sentence with a specific fact, not just a topic name]

Write every section completely. Real content only."""

def prompt_practice(s, d):
    return f"""You are a senior question writer. Create a COMPLETE practice bank.
Subject: {s} | Level: {d} — {LEVEL[d]}
Target: 150+ questions with full answers.
No star symbols anywhere.

# {s} — Practice Question Bank ({d} Level)

## PART 1 — Foundation Questions (50 Questions)
[50 questions on definitions and basic concepts]
**Q[n].** [Question]
**Answer:** [Full 2-4 sentence answer with explanation]

## PART 2 — Application Questions (50 Questions)
[50 scenario-based questions]
**Q[n].** [Scenario + question]
**Answer:** [Full 3-5 sentence answer with reasoning]

## PART 3 — Analysis and Evaluation (30 Questions)
[30 analytical questions]
**Q[n].** [Complex analytical question]
**Answer:** [Detailed 4-6 sentence analytical answer]

## PART 4 — Case Studies (10 Cases × 3 questions = 30 questions)
**Case [n]: [Title]**
Background: [2 paragraph scenario]
(a) [Question] | Answer: [Full answer]
(b) [Question] | Answer: [Full answer]
(c) [Question] | Answer: [Full answer]

## PART 5 — True/False with Justification (30 Statements)
**B[n].** [Statement]
**[TRUE/FALSE]** — [2-3 sentence justification]

Write all 170 questions and all answers completely."""

def build_prompt(s, d, dt):
    if dt == "notes":      return prompt_notes(s, d)
    if dt == "exam":       return prompt_exam(s, d)
    if dt == "summary":    return prompt_summary(s, d)
    if dt == "practice_q": return prompt_practice(s, d)
    return prompt_notes(s, d)

# ── Cover art ─────────────────────────────────────────────────────────────────
THEMES = {
    "cyber":     {"bg":(10,10,15),   "a1":(0,255,65),   "a2":(0,180,40)},
    "law":       {"bg":(20,14,0),    "a1":(201,168,76), "a2":(240,208,128)},
    "nursing":   {"bg":(0,20,40),    "a1":(0,180,220),  "a2":(100,220,240)},
    "business":  {"bg":(10,14,22),   "a1":(41,121,255), "a2":(130,177,255)},
    "psychology":{"bg":(20,5,45),    "a1":(180,80,240), "a2":(210,140,255)},
    "default":   {"bg":(12,12,22),   "a1":(92,107,192), "a2":(159,168,218)},
}

def theme_key(s):
    s = s.lower()
    if "cyber" in s: return "cyber"
    if "law" in s:   return "law"
    if "nurs" in s:  return "nursing"
    if "business" in s or "finance" in s: return "business"
    if "psych" in s: return "psychology"
    return "default"

def draw_art(canvas, W, H, tk):
    from reportlab.lib import colors as C
    import random
    T = THEMES.get(tk, THEMES["default"])

    if tk == "cyber":
        rng = random.Random(7)
        chars = "01アイウエオカキクABCDEF<>{}[]"
        canvas.setFont("Courier-Bold", 8)
        for col in range(int(W/11)):
            x = col*11+5; n = rng.randint(6,22)
            sy = rng.randint(int(H*0.05), int(H*0.9))
            for i in range(n):
                y = sy - i*11
                if y < 0: break
                alpha = max(0.05, 0.85 - i*0.07)
                g = rng.uniform(0.55,1.0) if i>0 else 1.0
                br = 1.0 if i==0 else 0.0
                canvas.setFillColor(C.Color(br*0.8, g, br*0.8, alpha=alpha))
                canvas.drawString(x, y, rng.choice(chars))
        canvas.setFillColor(C.Color(0,0,0,alpha=0.88))
        canvas.rect(W*0.39,H*0.07,W*0.22,H*0.30,fill=1,stroke=0)
        p = canvas.beginPath()
        p.moveTo(W*0.39,H*0.37); p.curveTo(W*0.33,H*0.46,W*0.34,H*0.58,W*0.39,H*0.60)
        p.lineTo(W*0.61,H*0.60); p.curveTo(W*0.66,H*0.58,W*0.67,H*0.46,W*0.61,H*0.37)
        p.close(); canvas.drawPath(p,fill=1,stroke=0)
        canvas.setFillColor(C.Color(0.03,0.03,0.03,alpha=0.95))
        canvas.ellipse(W*0.43,H*0.44,W*0.57,H*0.57,fill=1,stroke=0)
        canvas.setFillColor(C.Color(0,1,0.3,alpha=0.22))
        canvas.rect(W*0.40,H*0.09,W*0.20,H*0.12,fill=1,stroke=0)

    elif tk == "law":
        gold = C.Color(0.79,0.66,0.30)
        for cx in [W*0.10, W*0.90]:
            canvas.setFillColor(C.Color(0.45,0.38,0.12,alpha=0.45))
            canvas.rect(cx-14,0,28,H*0.82,fill=1,stroke=0)
            canvas.rect(cx-20,H*0.82,40,16,fill=1,stroke=0)
            canvas.rect(cx-20,0,40,16,fill=1,stroke=0)
        canvas.setFillColor(C.Color(0.45,0.38,0.12,alpha=0.3))
        p=canvas.beginPath(); p.moveTo(W*0.05,H*0.82); p.lineTo(W*0.5,H*0.92); p.lineTo(W*0.95,H*0.82); p.close()
        canvas.drawPath(p,fill=1,stroke=0)
        canvas.setStrokeColor(gold); canvas.setFillColor(gold); canvas.setLineWidth(1.8)
        bx,by=W/2,H*0.74
        canvas.line(bx,by-160,bx,by); canvas.line(bx-85,by,bx+85,by)
        canvas.line(bx-85,by,bx-85,by-48); canvas.line(bx+85,by,bx+85,by-48)
        canvas.setFillColor(C.Color(0.75,0.58,0.15,alpha=0.65))
        canvas.ellipse(bx-112,by-58,bx-58,by-48,fill=1)
        canvas.ellipse(bx+58,by-58,bx+112,by-48,fill=1)
        canvas.setFillColor(gold); canvas.circle(bx,by+8,7,fill=1)

    elif tk == "nursing":
        canvas.setStrokeColor(C.Color(0,0.4,0.6,alpha=0.12)); canvas.setLineWidth(0.4)
        for y in range(0,int(H),30): canvas.line(0,y,W,y)
        for x in range(0,int(W),30): canvas.line(x,0,x,H)
        cx,cy,arm,th=W/2,H*0.70,62,26
        canvas.setFillColor(C.Color(0,0.65,0.85,alpha=0.72))
        canvas.rect(cx-th/2,cy-arm,th,arm*2,fill=1,stroke=0)
        canvas.rect(cx-arm,cy-th/2,arm*2,th,fill=1,stroke=0)
        blue=C.Color(0,0.7,0.86)
        canvas.setStrokeColor(blue); canvas.setLineWidth(2.5)
        pts=[0,H*0.26,W*0.12,H*0.26,W*0.19,H*0.33,W*0.24,H*0.16,W*0.29,H*0.36,
             W*0.33,H*0.26,W*0.44,H*0.26,W*0.51,H*0.26,W*0.58,H*0.33,
             W*0.63,H*0.16,W*0.68,H*0.36,W*0.72,H*0.26,W,H*0.26]
        p=canvas.beginPath(); p.moveTo(pts[0],pts[1])
        for i in range(2,len(pts),2): p.lineTo(pts[i],pts[i+1])
        canvas.drawPath(p,stroke=1,fill=0)
        for px,py in [(W*0.24,H*0.16),(W*0.63,H*0.16)]:
            canvas.setFillColor(C.Color(0,0.9,1.0,alpha=0.9)); canvas.circle(px,py,5,fill=1)

    elif tk == "business":
        buildings=[(0.04,0.22),(0.11,0.33),(0.18,0.26),(0.24,0.42),(0.31,0.30),
                   (0.38,0.48),(0.46,0.36),(0.53,0.54),(0.60,0.38),(0.67,0.28),
                   (0.74,0.40),(0.81,0.24),(0.87,0.33),(0.93,0.20)]
        bw=W*0.065
        for bx,bh in buildings:
            canvas.setFillColor(C.Color(0.08,0.16,0.42,alpha=0.5))
            canvas.rect(bx*W,0,bw,bh*H,fill=1,stroke=0)
            for wy in range(8,int(bh*H)-8,16):
                for wc in range(2):
                    canvas.setFillColor(C.Color(0.35,0.65,1.0,alpha=0.38))
                    canvas.rect(bx*W+4+wc*13,wy,7,9,fill=1,stroke=0)
        bars=[0.18,0.28,0.24,0.38,0.34,0.50,0.46,0.60,0.56,0.72]
        sx=W*0.10; bw2=20; gap=8
        for i,bh in enumerate(bars):
            canvas.setFillColor(C.Color(0.08,0.35+i*0.04,1.0,alpha=min(0.35+i*0.06,0.85)))
            canvas.rect(sx+i*(bw2+gap),H*0.10,bw2,bh*H*0.58,fill=1,stroke=0)
        canvas.setStrokeColor(C.Color(0.4,0.85,1.0,alpha=0.8)); canvas.setLineWidth(2)
        trend=canvas.beginPath(); trend.moveTo(sx+bw2/2,H*0.10+bars[0]*H*0.58)
        for i,bh in enumerate(bars[1:],1): trend.lineTo(sx+i*(bw2+gap)+bw2/2,H*0.10+bh*H*0.58)
        canvas.drawPath(trend,stroke=1,fill=0)

    elif tk == "psychology":
        nodes=[]; layers=[[W*0.15,W*0.32,W*0.50,W*0.68,W*0.85],[W*0.22,W*0.40,W*0.60,W*0.78],[W*0.15,W*0.32,W*0.50,W*0.68,W*0.85]]
        ys=[H*0.20,H*0.40,H*0.60]
        for li,(xs,y) in enumerate(zip(layers,ys)):
            for x in xs: nodes.append((x,y,li))
        canvas.setLineWidth(0.5)
        for x1,y1,l1 in nodes:
            for x2,y2,l2 in nodes:
                if l2==l1+1:
                    canvas.setStrokeColor(C.Color(0.55,0.15,0.85,alpha=0.18))
                    canvas.line(x1,y1,x2,y2)
        for x,y,_ in nodes:
            canvas.setFillColor(C.Color(0.65,0.15,0.95,alpha=0.65)); canvas.circle(x,y,7,fill=1,stroke=0)
            canvas.setFillColor(C.Color(0.88,0.60,1.0,alpha=0.9));   canvas.circle(x,y,3,fill=1,stroke=0)
        canvas.setStrokeColor(C.Color(0.75,0.25,1.0,alpha=0.6)); canvas.setFillColor(C.Color(0.35,0.02,0.55,alpha=0.28)); canvas.setLineWidth(2)
        p=canvas.beginPath()
        p.moveTo(W*0.28,H*0.68); p.curveTo(W*0.16,H*0.75,W*0.14,H*0.88,W*0.28,H*0.92)
        p.curveTo(W*0.33,H*0.96,W*0.45,H*0.97,W*0.50,H*0.94); p.curveTo(W*0.55,H*0.97,W*0.67,H*0.96,W*0.72,H*0.92)
        p.curveTo(W*0.86,H*0.88,W*0.84,H*0.75,W*0.72,H*0.68); p.curveTo(W*0.64,H*0.62,W*0.55,H*0.60,W*0.50,H*0.62)
        p.curveTo(W*0.45,H*0.60,W*0.36,H*0.62,W*0.28,H*0.68); p.close()
        canvas.drawPath(p,fill=1,stroke=1)
        canvas.setStrokeColor(C.Color(0.65,0.20,0.90,alpha=0.45)); canvas.setLineWidth(1.2)
        canvas.line(W*0.50,H*0.61,W*0.50,H*0.93)
    else:
        for i in range(10):
            canvas.setFillColor(C.Color(0.28,0.30,0.75,alpha=max(0.04,0.18-i*0.016)))
            canvas.circle(W/2,H*0.55,(60+i*30)*2.5,fill=1,stroke=0)

# ── PDF builder ───────────────────────────────────────────────────────────────
def make_pdf(subject, difficulty, doc_type, content):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.lib import colors as C
    from reportlab.platypus import (SimpleDocTemplate, Paragraph,
                                    Spacer, PageBreak, HRFlowable)
    from reportlab.lib.enums import TA_JUSTIFY, TA_CENTER

    out = DATA_DIR / "outputs"; out.mkdir(exist_ok=True)
    slug = f"{subject.replace(' ','_').replace('&','and')}_{doc_type}_{difficulty}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    path = out / f"{slug}.pdf"

    tk = theme_key(subject)
    T  = THEMES.get(tk, THEMES["default"])
    bg = C.Color(*[v/255 for v in T["bg"]])
    a1 = C.Color(*[v/255 for v in T["a1"]])
    a2 = C.Color(*[v/255 for v in T["a2"]])
    W, H = A4

    NAVY=C.HexColor("#1a237e"); BLUE=C.HexColor("#283593"); MED=C.HexColor("#3949ab")
    GRN=C.HexColor("#1b5e20");  PUR=C.HexColor("#4a148c");  LGRY=C.HexColor("#cccccc")
    GRY=C.HexColor("#555555")

    def S(nm, **kw):
        d=dict(fontName="Helvetica",fontSize=10.5,leading=17,spaceAfter=5); d.update(kw)
        return ParagraphStyle(nm, **d)

    st={
        "h1":  S("h1",  fontName="Helvetica-Bold",fontSize=18,textColor=NAVY,spaceAfter=10,spaceBefore=20),
        "h2":  S("h2",  fontName="Helvetica-Bold",fontSize=14,textColor=BLUE,spaceAfter=8,spaceBefore=14),
        "h3":  S("h3",  fontName="Helvetica-Bold",fontSize=12,textColor=MED, spaceAfter=6,spaceBefore=10),
        "h4":  S("h4",  fontName="Helvetica-Bold",fontSize=11,textColor=MED, spaceAfter=4,spaceBefore=8,leftIndent=8),
        "body":S("body",alignment=TA_JUSTIFY),
        "bull":S("bull",leftIndent=20,spaceAfter=3),
        "num": S("num", leftIndent=20,spaceAfter=3),
        "ans": S("ans", textColor=GRN, leftIndent=20,fontName="Helvetica-Bold"),
        "key": S("key", textColor=PUR, leftIndent=20,fontName="Helvetica-Bold"),
        "q":   S("q",   fontName="Helvetica-Bold"),
    }

    def cover(c,doc):
        c.saveState()
        c.setFillColor(bg); c.rect(0,0,W,H,fill=1,stroke=0)
        draw_art(c,W,H,tk)
        c.setFillColor(C.Color(0,0,0,alpha=0.60)); c.rect(0,H*0.20,W,H*0.60,fill=1,stroke=0)
        c.setFillColor(a1); c.rect(0,H-6,W,6,fill=1,stroke=0); c.rect(0,0,W,6,fill=1,stroke=0)
        c.setFillColor(a1); c.setFont("Helvetica-Bold",36); c.drawCentredString(W/2,H*0.70,subject.upper())
        c.setStrokeColor(a1); c.setLineWidth(1.5); c.line(W*0.18,H*0.675,W*0.82,H*0.675)
        c.setFillColor(a2); c.setFont("Helvetica-Bold",17); c.drawCentredString(W/2,H*0.635,DOC_LABELS.get(doc_type,"").upper())
        dc={"Beginner":C.Color(0.10,0.55,0.22),"Intermediate":C.Color(0.82,0.36,0.0),"Advanced":C.Color(0.72,0.10,0.10)}.get(difficulty,a1)
        bw=160;bh=28;bx=W/2-bw/2;by=H*0.583
        c.setFillColor(dc); c.roundRect(bx,by,bw,bh,7,fill=1,stroke=0)
        c.setFillColor(C.white); c.setFont("Helvetica-Bold",12); c.drawCentredString(W/2,by+8,f"◆  {difficulty.upper()} LEVEL  ◆")
        c.setFillColor(C.Color(1,1,1,alpha=0.72)); c.setFont("Helvetica",10)
        my=H*0.510
        for lb,v in [("Subject",subject),("Level",difficulty),("Type",DOC_LABELS.get(doc_type,"")),("Generated",datetime.now().strftime("%B %d, %Y"))]:
            c.drawCentredString(W/2,my,f"{lb}:   {v}"); my-=14
        c.restoreState()

    def page(c,doc):
        c.saveState()
        c.setStrokeColor(a1); c.setLineWidth(0.8); c.line(2*cm,H-1.35*cm,W-2*cm,H-1.35*cm)
        c.setFont("Helvetica-Bold",8); c.setFillColor(a1); c.drawString(2*cm,H-1.18*cm,subject.upper())
        c.setFont("Helvetica",8); c.setFillColor(GRY); c.drawRightString(W-2*cm,H-1.18*cm,DOC_LABELS.get(doc_type,""))
        c.setStrokeColor(LGRY); c.setLineWidth(0.5); c.line(2*cm,1.5*cm,W-2*cm,1.5*cm)
        c.setFont("Helvetica",8); c.setFillColor(GRY)
        c.drawCentredString(W/2,1.0*cm,f"{subject}  ·  {difficulty}  ·  Page {doc.page-1}")
        c.restoreState()

    story=[PageBreak()]
    for raw in content.split("\n"):
        line=raw.rstrip()
        if not line: story.append(Spacer(1,0.20*cm)); continue
        if line.startswith("═══") or line.startswith("───"):
            story.append(Spacer(1,0.25*cm)); story.append(HRFlowable(width="100%",thickness=1.2,color=NAVY)); story.append(Spacer(1,0.20*cm)); continue
        if re.match(r'^# ',line) and not re.match(r'^##',line):
            story.append(Spacer(1,0.3*cm)); story.append(Paragraph(line[2:],st["h1"]))
        elif re.match(r'^## ',line):
            story.append(Spacer(1,0.25*cm)); story.append(HRFlowable(width="100%",thickness=0.3,color=LGRY)); story.append(Paragraph(line[3:],st["h2"]))
        elif re.match(r'^### ',line): story.append(Paragraph(line[4:],st["h3"]))
        elif re.match(r'^#### ',line): story.append(Paragraph(line[5:],st["h4"]))
        elif re.match(r'^[-•] ',line): story.append(Paragraph("• "+line[2:],st["bull"]))
        elif re.match(r'^\d+\. ',line): story.append(Paragraph(line,st["num"]))
        elif re.match(r'^\*\*Q\d',line) or re.match(r'^\*\*B\d',line) or re.match(r'^\*\*Case',line):
            story.append(Paragraph(re.sub(r'\*\*(.+?)\*\*',r'<b>\1</b>',line),st["q"]))
        elif re.match(r'^\*\*Answer',line,re.I) or re.match(r'^Answer:',line,re.I) or re.match(r'^\*\*(TRUE|FALSE)\*\*',line):
            story.append(Paragraph(re.sub(r'\*\*(.+?)\*\*',r'<b>\1</b>',line),st["ans"]))
        elif re.match(r'^[QBC]\d{1,3}\.',line) or re.match(r'^[DE]\d{1,2}\.',line):
            story.append(Paragraph(line,st["key"]))
        else:
            story.append(Paragraph(re.sub(r'\*\*(.+?)\*\*',r'<b>\1</b>',line),st["body"]))

    SimpleDocTemplate(str(path),pagesize=A4,leftMargin=2.5*cm,rightMargin=2.5*cm,
                      topMargin=2.0*cm,bottomMargin=2.0*cm
    ).build(story,onFirstPage=cover,onLaterPages=page)
    return str(path)

# ── DOCX builder ──────────────────────────────────────────────────────────────
def make_docx(subject, difficulty, doc_type, content):
    from docx import Document
    from docx.shared import Pt, Inches, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    doc=Document()
    for s in doc.sections:
        s.top_margin=Inches(1);s.bottom_margin=Inches(1);s.left_margin=Inches(1.2);s.right_margin=Inches(1.2)
    T=THEMES.get(theme_key(subject),THEMES["default"])
    acc=RGBColor(*T["a1"]); ac2=RGBColor(*T["a2"])
    NAVY=RGBColor(26,35,126); BLUE=RGBColor(40,53,147); MED=RGBColor(57,73,171)
    GRN=RGBColor(27,94,32);   PUR=RGBColor(74,20,140)
    for _ in range(5): doc.add_paragraph()
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run("─"*52); r.font.color.rgb=acc; r.font.size=Pt(8)
    doc.add_paragraph()
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run(subject.upper()); r.bold=True; r.font.size=Pt(28); r.font.color.rgb=acc
    doc.add_paragraph()
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run(DOC_LABELS.get(doc_type,"").upper()); r.bold=True; r.font.size=Pt(17); r.font.color.rgb=ac2
    doc.add_paragraph()
    dc={"Beginner":RGBColor(25,140,57),"Intermediate":RGBColor(210,92,0),"Advanced":RGBColor(183,28,28)}
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run(f"◆  {difficulty.upper()} LEVEL  ◆"); r.bold=True; r.font.size=Pt(13); r.font.color.rgb=dc.get(difficulty,acc)
    for _ in range(3): doc.add_paragraph()
    for lb,v in [("Subject",subject),("Level",difficulty),("Document Type",DOC_LABELS.get(doc_type,"")),("Generated",datetime.now().strftime("%B %d, %Y"))]:
        p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
        r1=p.add_run(f"{lb}:  "); r1.bold=True; r1.font.color.rgb=acc; r1.font.size=Pt(11)
        r2=p.add_run(v); r2.font.size=Pt(11)
    doc.add_paragraph()
    p=doc.add_paragraph(); p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    r=p.add_run("─"*52); r.font.color.rgb=acc; r.font.size=Pt(8)
    doc.add_page_break()
    for raw in content.split("\n"):
        line=raw.rstrip()
        if not line: continue
        if re.match(r'^# ',line) and not re.match(r'^##',line):
            h=doc.add_heading(line[2:],level=1)
            for r in h.runs: r.font.color.rgb=NAVY
        elif re.match(r'^## ',line):
            h=doc.add_heading(line[3:],level=2)
            for r in h.runs: r.font.color.rgb=BLUE
        elif re.match(r'^### ',line):
            h=doc.add_heading(line[4:],level=3)
            for r in h.runs: r.font.color.rgb=MED
        elif re.match(r'^#### ',line): doc.add_heading(line[5:],level=4)
        elif re.match(r'^[-•] ',line): doc.add_paragraph(line[2:],style="List Bullet")
        elif re.match(r'^\d+\. ',line): doc.add_paragraph(line,style="List Number")
        elif re.match(r'^═══|^───',line): doc.add_paragraph()
        elif re.match(r'^Answer:',line,re.I) or re.match(r'^\*\*Answer',line,re.I) or re.match(r'^\*\*(TRUE|FALSE)\*\*',line):
            p=doc.add_paragraph(); txt=re.sub(r'\*\*(.+?)\*\*',r'\1',line)
            r=p.add_run(txt); r.font.color.rgb=GRN; r.bold=True; r.font.size=Pt(11)
        elif re.match(r'^[QBC]\d{1,3}\.',line) or re.match(r'^[DE]\d{1,2}\.',line):
            p=doc.add_paragraph(); r=p.add_run(line); r.font.color.rgb=PUR; r.font.size=Pt(11)
        else:
            doc.add_paragraph(re.sub(r'\*\*(.+?)\*\*',r'\1',line))
    for s in doc.sections:
        fp=s.footer.paragraphs[0]; fp.alignment=WD_ALIGN_PARAGRAPH.CENTER
        r=fp.add_run(f"{subject}  ·  {DOC_LABELS.get(doc_type,'')}  ·  {difficulty}  ·  {datetime.now().strftime('%d %b %Y')}")
        r.font.size=Pt(8); r.font.color.rgb=RGBColor(170,170,170)
    out=DATA_DIR/"outputs"; out.mkdir(exist_ok=True)
    slug=f"{subject.replace(' ','_').replace('&','and')}_{doc_type}_{difficulty}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    path=out/f"{slug}.docx"; doc.save(str(path)); return str(path)

# ── FastAPI ────────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app):
    init_db(); (DATA_DIR/"outputs").mkdir(exist_ok=True); yield

app = FastAPI(lifespan=lifespan)
app.add_middleware(CORSMiddleware,allow_origins=["*"],allow_methods=["*"],allow_headers=["*"])

class KeysIn(BaseModel):
    claude:str=""; gemini:str=""; groq:str=""
class GenIn(BaseModel):
    subject:str; difficulty:str; doc_type:str; fmt:str="pdf"

@app.get("/api/ping")
def ping(): return JSONResponse({"ok":True,"version":"1.5"})

@app.get("/api/keys/status")
def key_status():
    k=get_keys(); return JSONResponse({a:bool(v) for a,v in k.items()})

@app.post("/api/keys/save")
def save_keys(p:KeysIn):
    if p.claude.strip(): db_set("claude_key",p.claude.strip())
    if p.gemini.strip(): db_set("gemini_key",p.gemini.strip())
    if p.groq.strip():   db_set("groq_key",p.groq.strip())
    return JSONResponse({"ok":True})

@app.get("/api/subjects")
def get_subjects(): return JSONResponse(SUBJECTS)

@app.get("/api/tokens")
def get_tokens():
    used = get_token_stats()
    result = {}
    for api in ["claude","gemini","groq"]:
        u = used.get(api, 0)
        limit = TOKEN_LIMITS.get(api, 500_000)
        result[api] = {
            "used":      u,
            "limit":     limit,
            "remaining": max(0, limit - u),
            "pct":       round(u / limit * 100, 1) if limit else 0,
        }
    return JSONResponse(result)

@app.post("/api/generate")
async def generate(req:GenIn):
    if not any_key(): raise HTTPException(400,"No API keys configured. Add them in API Keys.")
    if req.subject not in SUBJECTS: raise HTTPException(400,f"Unknown subject")
    if req.doc_type not in DOC_LABELS: raise HTTPException(400,"Unknown document type")
    keys=get_keys()
    prefer="claude" if keys.get("claude") else ("gemini" if keys.get("gemini") else "groq")
    prompt=build_prompt(req.subject,req.difficulty,req.doc_type)
    print(f"\n  📝  {req.subject} / {req.difficulty} / {req.doc_type}  →  {prefer}")
    text,tokens,duration,api_used=await run_ai(prompt,prefer)
    text=clean(text); wc=len(text.split())
    min_w=MIN_WORDS.get(req.doc_type,4000)
    if wc < min_w*0.65:
        print(f"  ⚠  {wc} words — retrying...")
        try:
            t2,tok2,dur2,api_used=await run_ai(prompt+"\n\nCRITICAL: Write the COMPLETE document. Minimum 8000 words. Every section in full.",prefer)
            t2=clean(t2)
            if len(t2.split())>wc: text,tokens,duration=t2,tokens+tok2,duration+dur2; wc=len(text.split())
        except: pass
    print(f"  ✓  {wc} words · {tokens} tokens · {round(duration,1)}s")
    fpath=make_pdf(req.subject,req.difficulty,req.doc_type,text) if req.fmt=="pdf" else make_docx(req.subject,req.difficulty,req.doc_type,text)
    c=get_db()
    c.execute("INSERT INTO documents(subject,difficulty,doc_type,title,content,file_path,api_used,tokens,words,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (req.subject,req.difficulty,req.doc_type,f"{req.subject} — {DOC_LABELS[req.doc_type]} ({req.difficulty})",text,fpath,api_used,tokens,wc,datetime.now().isoformat()))
    c.commit(); gen_id=c.lastrowid; c.close()
    return JSONResponse({"ok":True,"id":gen_id,"words":wc,"tokens":tokens,"api":api_used,"duration":round(duration,1),"fmt":req.fmt.upper()})

@app.get("/api/history")
def get_history():
    c=get_db()
    rows=c.execute("SELECT id,subject,difficulty,doc_type,words,api_used,created_at FROM documents ORDER BY id DESC LIMIT 50").fetchall()
    c.close(); return JSONResponse([dict(r) for r in rows])

@app.get("/api/download/{doc_id}")
def download(doc_id:int):
    c=get_db(); row=c.execute("SELECT file_path,title FROM documents WHERE id=?",(doc_id,)).fetchone(); c.close()
    if not row: raise HTTPException(404,"Not found")
    fp=row["file_path"]
    if not fp or not Path(fp).exists(): raise HTTPException(404,"File missing — regenerate")
    ext=Path(fp).suffix
    safe=re.sub(r"[^\w\-]","_",row["title"])+ext
    return FileResponse(fp,filename=safe,media_type="application/pdf" if ext==".pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

@app.get("/api/stats")
def get_stats():
    c=get_db()
    total=c.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    words=c.execute("SELECT SUM(words) FROM documents").fetchone()[0] or 0
    tokens=c.execute("SELECT SUM(tokens) FROM documents").fetchone()[0] or 0
    c.close(); return JSONResponse({"total":total,"total_words":words,"total_tokens":tokens})

@app.get("/",response_class=HTMLResponse)
def ui():
    return HTMLResponse(UI, headers={"Cache-Control":"no-store,no-cache","Pragma":"no-cache"})

# ─────────────────────────────────────────────────────────────────────────────
UI = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>AI Content Generator v1.5</title>
<style>
:root{--bg:#0c0c14;--sf:#14141e;--sf2:#1c1c28;--bd:#28283a;--ac:#5c6bc0;--ac2:#7986cb;
  --gn:#388e3c;--rd:#d32f2f;--yl:#f57f17;--tx:#e4e4f0;--mt:#6a6a8a;--r:9px;}
*{margin:0;padding:0;box-sizing:border-box;}
body{background:var(--bg);color:var(--tx);font-family:'Segoe UI',system-ui,sans-serif;
  min-height:100vh;display:grid;grid-template-columns:240px 1fr;}
aside{background:var(--sf);border-right:1px solid var(--bd);padding:18px 12px 24px;
  display:flex;flex-direction:column;gap:4px;position:sticky;top:0;height:100vh;overflow-y:auto;}
.logo{font-size:15px;font-weight:700;color:var(--ac2);padding:6px 10px 2px;}
.ver{font-size:10px;color:var(--mt);padding:0 10px 14px;letter-spacing:.05em;}
.nsec{font-size:10px;text-transform:uppercase;letter-spacing:.1em;color:var(--mt);padding:12px 10px 4px;}
.nav{padding:9px 12px;border-radius:7px;cursor:pointer;font-size:13px;color:var(--mt);
  display:flex;align-items:center;gap:8px;transition:.15s;}
.nav:hover{background:var(--sf2);color:var(--tx);}
.nav.active{background:var(--ac);color:#fff;}
.adot{display:flex;align-items:center;gap:7px;font-size:11.5px;color:var(--mt);padding:3px 10px;}
.dot{width:7px;height:7px;border-radius:50%;background:var(--bd);flex-shrink:0;}
.dot.on{background:var(--gn);}
main{display:flex;flex-direction:column;}
.topbar{background:var(--sf);border-bottom:1px solid var(--bd);padding:13px 24px;
  display:flex;align-items:center;justify-content:space-between;position:sticky;top:0;z-index:10;}
.ptitle{font-size:15px;font-weight:600;}
.ct{padding:24px;flex:1;}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:20px;}
.stat{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r);padding:16px;text-align:center;}
.sv{font-size:24px;font-weight:700;color:var(--ac2);}
.sl{font-size:11px;color:var(--mt);margin-top:3px;}
.card{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r);padding:20px;margin-bottom:16px;}
.card h2{font-size:14px;margin-bottom:16px;}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:12px;}
.fg{display:flex;flex-direction:column;gap:5px;}
label{font-size:11.5px;color:var(--mt);}
select,input[type=password]{background:var(--sf2);border:1px solid var(--bd);border-radius:7px;
  color:var(--tx);padding:9px 11px;font-size:13px;font-family:inherit;width:100%;outline:none;transition:.15s;}
select:focus,input[type=password]:focus{border-color:var(--ac);}
.btn{padding:10px 18px;border-radius:7px;font-size:13px;font-weight:600;cursor:pointer;
  border:none;transition:.15s;display:inline-flex;align-items:center;gap:6px;}
.btn-p{background:var(--ac);color:#fff;width:100%;justify-content:center;font-size:13.5px;padding:12px;}
.btn-p:hover:not(:disabled){background:var(--ac2);}
.btn-p:disabled{opacity:.38;cursor:not-allowed;}
.btn-g{background:var(--gn);color:#fff;font-size:12px;padding:8px 15px;}
.btn-g:hover{filter:brightness(1.15);}
.pn{display:none;}.pn.active{display:block;}
.al{padding:11px 15px;border-radius:7px;font-size:13px;margin-bottom:12px;}
.al-ok{background:#1b3a1b;color:#66bb6a;border:1px solid #2e5c2e;}
.al-err{background:#3a1b1b;color:#ef5350;border:1px solid #5c2e2e;}
.al-inf{background:#1b1b3a;color:var(--ac2);border:1px solid #2e2e5c;}
.loading{text-align:center;padding:24px;}
.spinner{border:3px solid var(--bd);border-top:3px solid var(--ac);border-radius:50%;
  width:36px;height:36px;animation:spin 1s linear infinite;margin:0 auto 14px;}
@keyframes spin{to{transform:rotate(360deg);}}
.loading p{color:var(--mt);font-size:13px;line-height:1.8;}
.loading .t{color:var(--ac2);font-weight:600;font-size:15px;}
.result{background:var(--sf2);border:1px solid var(--bd);border-radius:var(--r);padding:18px;margin-top:14px;}
.result h3{font-size:14px;margin-bottom:12px;color:var(--ac2);}
.badges{display:flex;flex-wrap:wrap;gap:7px;margin-bottom:14px;}
.badge{padding:4px 10px;border-radius:20px;font-size:11.5px;font-weight:600;}
.b-bl{background:#1a237e28;color:var(--ac2);}
.b-gn{background:#1b5e2028;color:#66bb6a;}
.b-yl{background:#e65c0028;color:#ffb300;}
.hint{background:var(--sf2);border:1px solid var(--bd);border-radius:7px;padding:9px 13px;
  font-size:11.5px;color:var(--mt);margin-bottom:13px;display:flex;flex-wrap:wrap;gap:8px;}
.hint span{color:var(--yl);font-weight:600;}
.hi{padding:12px 14px;background:var(--sf2);border-radius:7px;margin-bottom:8px;
  border-left:3px solid var(--ac);display:flex;justify-content:space-between;align-items:center;gap:10px;}
.hi:hover{border-left-color:var(--ac2);}
.ht{font-size:13px;font-weight:600;margin-bottom:3px;}
.hm{font-size:11px;color:var(--mt);display:flex;gap:10px;flex-wrap:wrap;}
.krow{display:flex;gap:10px;align-items:flex-end;margin-bottom:12px;}
.krow .fg{flex:1;}
.ki{font-size:18px;padding-bottom:9px;}
/* Token meter */
.tok-grid{display:flex;flex-direction:column;gap:14px;}
.tok-row{display:flex;flex-direction:column;gap:6px;}
.tok-header{display:flex;justify-content:space-between;align-items:center;}
.tok-name{font-size:13px;font-weight:600;}
.tok-nums{font-size:11.5px;color:var(--mt);}
.tok-bar{height:8px;background:var(--sf2);border-radius:4px;overflow:hidden;}
.tok-fill{height:100%;border-radius:4px;transition:width .5s;}
.tok-fill.low{background:#388e3c;}
.tok-fill.mid{background:#f57f17;}
.tok-fill.high{background:#d32f2f;}
.tok-remaining{font-size:12px;font-weight:600;margin-top:2px;}
@media(max-width:700px){body{grid-template-columns:1fr;}aside{display:none;}
  .row{grid-template-columns:1fr;}.stats{grid-template-columns:1fr 1fr;}}
</style>
</head>
<body>
<aside>
  <div class="logo">📚 Content Generator</div>
  <div class="ver">v1.5 — Professional Edition</div>
  <div class="nsec">Menu</div>
  <div class="nav active" onclick="goto('generate',this)">✨ Generate</div>
  <div class="nav" onclick="goto('history',this)">📋 History</div>
  <div class="nav" onclick="goto('tokens',this)">🔋 Token Usage</div>
  <div class="nav" onclick="goto('settings',this)">⚙️ API Keys</div>
  <div style="flex:1"></div>
  <div class="nsec">API Status</div>
  <div class="adot"><div class="dot" id="dot-claude"></div>Claude</div>
  <div class="adot"><div class="dot" id="dot-gemini"></div>Gemini</div>
  <div class="adot"><div class="dot" id="dot-groq"></div>Groq (free)</div>
</aside>
<main>
  <div class="topbar">
    <div class="ptitle" id="ptitle">Generate Content</div>
    <div id="tbr"></div>
  </div>
  <div class="ct">

    <!-- GENERATE -->
    <div id="pn-generate" class="pn active">
      <div class="stats">
        <div class="stat"><div class="sv" id="s-docs">0</div><div class="sl">Documents</div></div>
        <div class="stat"><div class="sv" id="s-words">0</div><div class="sl">Words Generated</div></div>
        <div class="stat"><div class="sv" id="s-tok">0</div><div class="sl">Tokens Used</div></div>
      </div>
      <div class="card">
        <h2>New Document</h2>
        <div class="hint">
          Minimum sizes:
          <span>Notes 25+ pages</span>
          <span>Exam 200+ questions</span>
          <span>Summary 15+ pages</span>
          <span>Practice 150+ questions</span>
          <span>Answer keys at end</span>
        </div>
        <div class="row">
          <div class="fg"><label>Subject</label>
            <select id="sel-subject"><option value="">Select subject...</option></select></div>
          <div class="fg"><label>Difficulty</label>
            <select id="sel-diff">
              <option>Beginner</option><option selected>Intermediate</option><option>Advanced</option>
            </select></div>
        </div>
        <div class="row">
          <div class="fg"><label>Document Type</label>
            <select id="sel-type">
              <option value="notes">📝 Comprehensive Study Notes (25+ pages)</option>
              <option value="exam">📋 Mock Examination (200+ questions, answer key at end)</option>
              <option value="summary">📄 Revision Summary (15+ pages, full explanations)</option>
              <option value="practice_q">❓ Practice Question Bank (150+ questions)</option>
            </select></div>
          <div class="fg"><label>Export Format</label>
            <select id="sel-fmt">
              <option value="pdf">📄 PDF (recommended)</option>
              <option value="docx">📝 DOCX (Word)</option>
            </select></div>
        </div>
        <button class="btn btn-p" id="gen-btn" onclick="doGenerate()">🚀 Generate Document</button>
      </div>
      <div id="gen-out"></div>
    </div>

    <!-- HISTORY -->
    <div id="pn-history" class="pn">
      <div class="card"><h2>📋 Generation History</h2>
        <div id="hist-list"><p style="color:var(--mt)">No documents yet.</p></div></div>
    </div>

    <!-- TOKEN USAGE -->
    <div id="pn-tokens" class="pn">
      <div class="card">
        <h2>🔋 Token Usage</h2>
        <p style="font-size:12px;color:var(--mt);margin-bottom:18px">
          Tracks tokens used across all generations. Limits shown are reference values — actual limits depend on your plan.
        </p>
        <div class="tok-grid" id="tok-grid">
          <p style="color:var(--mt)">Loading...</p>
        </div>
        <div style="margin-top:18px">
          <button class="btn btn-p" style="width:auto;padding:9px 18px;" onclick="loadTokens()">↻ Refresh</button>
        </div>
      </div>
    </div>

    <!-- SETTINGS -->
    <div id="pn-settings" class="pn">
      <div class="card">
        <h2>⚙️ API Keys</h2>
        <p style="font-size:13px;color:var(--mt);margin-bottom:16px">
          Keys stored locally. You only need one.
          <strong style="color:#66bb6a">Groq is free.</strong>
        </p>
        <div id="key-alert"></div>
        <div class="krow">
          <div class="fg"><label>🤖 Claude — console.anthropic.com (best quality)</label>
            <input type="password" id="k-claude" placeholder="sk-ant-..."></div>
          <div class="ki" id="i-claude">⬜</div>
        </div>
        <div class="krow">
          <div class="fg"><label>🔮 Gemini — aistudio.google.com</label>
            <input type="password" id="k-gemini" placeholder="AIzaSy..."></div>
          <div class="ki" id="i-gemini">⬜</div>
        </div>
        <div class="krow">
          <div class="fg"><label>⚡ Groq — console.groq.com (free, fast)</label>
            <input type="password" id="k-groq" placeholder="gsk_..."></div>
          <div class="ki" id="i-groq">⬜</div>
        </div>
        <button class="btn btn-p" style="width:auto;padding:10px 22px;" onclick="saveKeys()">💾 Save Keys</button>
      </div>
    </div>

  </div>
</main>
<script>
const API='http://localhost:8000';
const DL={'notes':'Notes','exam':'Exam','summary':'Summary','practice_q':'Practice Q'};

function goto(n,el){
  document.querySelectorAll('.pn').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.nav').forEach(x=>x.classList.remove('active'));
  document.getElementById('pn-'+n).classList.add('active'); el.classList.add('active');
  document.getElementById('ptitle').textContent={generate:'Generate Content',history:'History',tokens:'Token Usage',settings:'API Keys'}[n];
  document.getElementById('tbr').innerHTML='';
  if(n==='history') loadHistory();
  if(n==='settings') loadKeyStatus();
  if(n==='tokens') loadTokens();
}

async function loadSubjects(){
  const d=await fetch(API+'/api/subjects').then(r=>r.json());
  const s=document.getElementById('sel-subject');
  d.forEach(x=>{const o=document.createElement('option');o.value=x;o.textContent=x;s.appendChild(o);});
}

async function doGenerate(){
  const subject=document.getElementById('sel-subject').value;
  const difficulty=document.getElementById('sel-diff').value;
  const doc_type=document.getElementById('sel-type').value;
  const fmt=document.getElementById('sel-fmt').value;
  const out=document.getElementById('gen-out');
  if(!subject){out.innerHTML='<div class="al al-err">Please select a subject first.</div>';return;}
  const btn=document.getElementById('gen-btn');
  btn.disabled=true;btn.textContent='⏳ Generating...';
  document.getElementById('tbr').innerHTML='';
  const msgs={notes:'Writing 25+ page study notes...',exam:'Building 200+ question exam (answer key at end)...',
    summary:'Writing 15+ page revision summary with full explanations...',practice_q:'Generating 150+ practice questions...'};
  let secs=0;
  const ticker=setInterval(()=>{secs++;const e=document.getElementById('etimer');if(e)e.textContent=secs+'s';},1000);
  out.innerHTML=`<div class="loading"><div class="spinner"></div>
    <p class="t">${msgs[doc_type]}</p>
    <p><span id="etimer">0s</span> elapsed &nbsp;·&nbsp; Large documents take 60–120 seconds.</p></div>`;
  try{
    const ctrl=new AbortController();
    const to=setTimeout(()=>ctrl.abort(),300000);
    let resp;
    try{
      resp=await fetch(API+'/api/generate',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({subject,difficulty,doc_type,fmt}),
        signal:ctrl.signal});
    }catch(fe){
      clearTimeout(to);clearInterval(ticker);
      out.innerHTML=fe.name==='AbortError'
        ?'<div class="al al-err">Timed out after 5 minutes.</div>'
        :`<div class="al al-err">Cannot reach server — make sure python3 app.py is running.</div>`;
      btn.disabled=false;btn.textContent='🚀 Generate Document';return;
    }
    clearTimeout(to);clearInterval(ticker);
    const raw=await resp.text();
    let d;
    try{d=JSON.parse(raw);}catch(_){
      out.innerHTML=`<div class="al al-err">Server error — check terminal.<br><small>${raw.slice(0,200)}</small></div>`;
      btn.disabled=false;btn.textContent='🚀 Generate Document';return;
    }
    if(!resp.ok){
      const msg=d.detail||'Failed';
      out.innerHTML=`<div class="al al-err">${msg.toLowerCase().includes('api key')?'No API keys — click <b>API Keys</b> in sidebar.':msg}</div>`;
    }else{
      const dlBtn=`<a href="${API}/api/download/${d.id}" download><button class="btn btn-g">⬇️ Download ${d.fmt}</button></a>`;
      out.innerHTML=`<div class="result"><h3>✅ Document Ready</h3>
        <div class="badges">
          <span class="badge b-gn">${(d.words||0).toLocaleString()} words</span>
          <span class="badge b-yl">${(d.tokens||0).toLocaleString()} tokens · ${d.duration}s</span>
          <span class="badge b-bl">${(d.api||'').toUpperCase()}</span>
          <span class="badge b-yl">${d.fmt}</span>
        </div>${dlBtn}</div>`;
      document.getElementById('tbr').innerHTML=dlBtn;
      loadStats();
    }
  }catch(e){clearInterval(ticker);out.innerHTML=`<div class="al al-err">${e.message}</div>`;}
  btn.disabled=false;btn.textContent='🚀 Generate Document';
}

async function loadHistory(){
  const d=await fetch(API+'/api/history').then(r=>r.json());
  const el=document.getElementById('hist-list');
  if(!d.length){el.innerHTML='<p style="color:var(--mt)">No documents yet.</p>';return;}
  el.innerHTML=d.map(h=>`
    <div class="hi">
      <div><div class="ht">${h.subject} — ${DL[h.doc_type]||h.doc_type}</div>
      <div class="hm"><span>${h.difficulty}</span><span>${(h.words||0).toLocaleString()} words</span>
        <span>${(h.api_used||'').toUpperCase()}</span>
        <span>${(h.created_at||'').slice(0,16).replace('T',' ')}</span></div></div>
      <a href="${API}/api/download/${h.id}" download><button class="btn btn-g">⬇️ Download</button></a>
    </div>`).join('');
}

async function loadTokens(){
  const d=await fetch(API+'/api/tokens').then(r=>r.json());
  const icons={'claude':'🤖','gemini':'🔮','groq':'⚡'};
  const html=Object.entries(d).map(([api,info])=>{
    const pct=Math.min(info.pct,100);
    const cls=pct<50?'low':pct<80?'mid':'high';
    const rem=info.remaining>999?(info.remaining/1000).toFixed(1)+'K':info.remaining;
    const used=info.used>999?(info.used/1000).toFixed(1)+'K':info.used;
    const lim=info.limit>999?(info.limit/1000).toFixed(0)+'K':info.limit;
    return `<div class="tok-row">
      <div class="tok-header">
        <span class="tok-name">${icons[api]||''} ${api.charAt(0).toUpperCase()+api.slice(1)}</span>
        <span class="tok-nums">${used} / ${lim} tokens used</span>
      </div>
      <div class="tok-bar"><div class="tok-fill ${cls}" style="width:${pct}%"></div></div>
      <div class="tok-remaining" style="color:${pct<50?'#66bb6a':pct<80?'#ffb300':'#ef5350'}">
        ${rem} tokens remaining (${100-pct}%)</div>
    </div>`;
  }).join('');
  document.getElementById('tok-grid').innerHTML=html;
}

async function loadStats(){
  const d=await fetch(API+'/api/stats').then(r=>r.json());
  document.getElementById('s-docs').textContent=d.total||0;
  const w=d.total_words||0;
  document.getElementById('s-words').textContent=w>999?(w/1000).toFixed(1)+'K':w;
  const t=d.total_tokens||0;
  document.getElementById('s-tok').textContent=t>999?(t/1000).toFixed(1)+'K':t;
}

async function loadKeyStatus(){
  const d=await fetch(API+'/api/keys/status').then(r=>r.json());
  ['claude','gemini','groq'].forEach(api=>{
    document.getElementById('dot-'+api).className='dot'+(d[api]?' on':'');
    document.getElementById('i-'+api).textContent=d[api]?'✅':'⬜';
  });
}

async function saveKeys(){
  const p={claude:document.getElementById('k-claude').value,
    gemini:document.getElementById('k-gemini').value,
    groq:document.getElementById('k-groq').value};
  const alert=document.getElementById('key-alert');
  if(!p.claude&&!p.gemini&&!p.groq){
    alert.innerHTML='<div class="al al-err">Enter at least one key.</div>';return;}
  await fetch(API+'/api/keys/save',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(p)});
  alert.innerHTML='<div class="al al-ok">✓ Keys saved!</div>';
  document.getElementById('k-claude').value='';
  document.getElementById('k-gemini').value='';
  document.getElementById('k-groq').value='';
  loadKeyStatus();
  setTimeout(()=>alert.innerHTML='',3000);
}

async function init(){
  await loadSubjects();await loadStats();await loadKeyStatus();
  const st=await fetch(API+'/api/keys/status').then(r=>r.json());
  if(!Object.values(st).some(Boolean))
    document.getElementById('gen-out').innerHTML=
      '<div class="al al-inf">👋 Welcome to v1.5! Click <b>API Keys</b> to add your keys first.</div>';
}
init();
</script>
</body>
</html>"""

if __name__=="__main__":
    init_db()
    (DATA_DIR/"outputs").mkdir(exist_ok=True)
    print("""
╔══════════════════════════════════════════════════════╗
║   📚  AI Content Generator  ·  v1.5                  ║
╠══════════════════════════════════════════════════════╣
║   Open  →  http://localhost:8000                     ║
║   Stop  →  Ctrl + C                                  ║
╚══════════════════════════════════════════════════════╝
""")
    try: webbrowser.open("http://localhost:8000")
    except: pass
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port,
                log_level="error", timeout_keep_alive=300)
