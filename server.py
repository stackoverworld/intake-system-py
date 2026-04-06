import json
import subprocess
import tempfile
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI()


def call_codex(prompt: str) -> str:
    """Call Codex CLI and return the text response."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        tmp_path = f.name

    result = subprocess.run(
        ["codex", "exec", "--skip-git-repo-check", "--json", "-c", 'model="gpt-5.4-mini"', prompt],
        capture_output=True,
        text=True,
        timeout=60,
    )

    # Parse JSONL output, find the agent message
    for line in result.stdout.strip().split("\n"):
        try:
            event = json.loads(line)
            if event.get("type") == "item.completed":
                return event["item"]["text"]
        except (json.JSONDecodeError, KeyError):
            continue

    raise RuntimeError(f"No response from Codex CLI. stderr: {result.stderr}")


class EnquiryInput(BaseModel):
    message: str


class ExtractedData(BaseModel):
    sender_type: str = "unknown"
    programme_name: str = ""
    location: str = ""
    age_range: str = ""
    fee: str = ""
    contact_email: str = ""
    intent: str = ""
    completeness: str = "minimal"
    is_spam: bool = False
    spam_reason: str = ""
    summary: str = ""
    has_partnership_intent: bool = False
    is_established_institution: bool = False


class ScoreResult(BaseModel):
    score: int = 0
    priority: str = "low"
    action: str = ""
    factors: list[str] = []


# ─── ENDPOINT 1: EXTRACT (AI-powered via Codex CLI) ─────────────────

@app.post("/extract")
def extract(input: EnquiryInput):
    # Handle empty or whitespace-only messages
    if not input.message or not input.message.strip():
        return {
            "sender_type": "unknown",
            "programme_name": "",
            "location": "",
            "age_range": "",
            "fee": "",
            "contact_email": "",
            "intent": "",
            "completeness": "minimal",
            "is_spam": True,
            "spam_reason": "Empty or blank message",
            "summary": "No content provided",
            "has_partnership_intent": False,
            "is_established_institution": False,
        }

    prompt = f"""You are an intake data extractor for Succeed, an education platform that connects students with programme providers, schools, and enrichment opportunities.

Analyze this enquiry and respond with ONLY a JSON object (no markdown, no code fences, no explanation). The JSON must have these fields:
- sender_type: one of "programme_provider", "school", "student", "organisation", "spam", "unknown"
- programme_name: name of the programme if mentioned, else ""
- location: location if mentioned, else ""
- age_range: target age range if mentioned, else ""
- fee: fee/cost if mentioned, else ""
- contact_email: email if present, else ""
- intent: brief description of what they want
- completeness: "full" if has programme details + contact + clear intent, "partial" if has some but missing key info, "minimal" if very little useful info
- is_spam: true if the message is clearly spam/marketing unrelated to education, false otherwise
- spam_reason: if is_spam is true, explain why, else ""
- summary: one-line summary of the enquiry
- has_partnership_intent: true if the sender is looking to partner, collaborate, expand reach, increase applications, or work together in any way. false if they are just asking a question or browsing
- is_established_institution: true if the sender appears to represent a recognized university, established school, known institution, or accredited organization. false if unknown or unclear

The enquiry:
\"\"\"{input.message}\"\"\""""

    response_text = call_codex(prompt)

    # Clean response - strip markdown fences if present
    text = response_text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()

    data = json.loads(text)
    return data


# ─── ENDPOINT 2: SCORE (deterministic, no AI) ───────────────────────

@app.post("/score")
def score(data: ExtractedData):
    points = 0
    factors = []

    # Spam check — immediate low score
    if data.is_spam:
        return ScoreResult(
            score=5,
            priority="spam",
            action="Archive. Do not respond.",
            factors=["Identified as spam: " + data.spam_reason]
        )

    # Sender type scoring
    sender_scores = {
        "programme_provider": 25,
        "school": 15,
        "organisation": 10,
        "student": 5,
        "unknown": 3,
    }
    s = sender_scores.get(data.sender_type, 3)
    points += s
    factors.append(f"sender_type={data.sender_type} → +{s}")

    # Programme details
    if data.programme_name:
        points += 10
        factors.append("has programme_name → +10")

    if data.location:
        points += 10
        factors.append("has location → +10")

    if data.age_range:
        points += 10
        factors.append("has age_range → +10")

    if data.fee:
        points += 10
        factors.append("has fee → +10")

    # Contact info
    if data.contact_email:
        points += 10
        factors.append("has contact_email → +10")

    # Completeness
    completeness_scores = {"full": 15, "partial": 8, "minimal": 0}
    c = completeness_scores.get(data.completeness, 0)
    points += c
    factors.append(f"completeness={data.completeness} → +{c}")

    # Intent clarity
    if data.intent and len(data.intent) > 10:
        points += 5
        factors.append("has clear intent → +5")

    # Partnership intent bonus (determined by AI in extraction step)
    if data.has_partnership_intent:
        points += 15
        factors.append("has partnership intent → +15")

    # Institutional credibility bonus (determined by AI in extraction step)
    if data.is_established_institution:
        points += 10
        factors.append("is established institution → +10")

    # Cap at 100
    points = min(points, 100)

    # Determine priority and action
    if points >= 65:
        priority = "high"
        action = "Schedule partnership call within 24h"
    elif points >= 35:
        priority = "medium"
        action = "Request more information from sender"
    else:
        priority = "low"
        action = "Log and review later"

    return ScoreResult(
        score=points,
        priority=priority,
        action=action,
        factors=factors
    )


# ─── ENDPOINT 3: RESPOND (AI-powered via Codex CLI) ─────────────────

class RespondInput(BaseModel):
    extracted: dict
    score: int
    priority: str
    action: str


@app.post("/respond")
def respond(input: RespondInput):
    # No response for spam
    if input.priority == "spam":
        return {"follow_up_message": ""}

    prompt = f"""You are writing a follow-up email on behalf of Succeed, an education platform that connects students with enrichment programmes and opportunities.

Based on the enquiry data and its priority, write a concise, professional follow-up message.

Priority: {input.priority}
Action: {input.action}

Guidelines:
- HIGH priority: Express strong interest, reference specific details from their programme, propose a call or meeting. Be enthusiastic but professional.
- MEDIUM priority: Thank them, acknowledge their interest, ask specific questions about what's missing (programme details, age range, fees, etc).
- LOW priority: Brief, polite acknowledgment. Suggest they check the website or provide more details if interested.

Keep the message under 150 words. Be warm but professional. Sign off as "The Succeed Team".

Reply with ONLY the email message text, no subject line, no markdown.

Enquiry data: {json.dumps(input.extracted)}"""

    response_text = call_codex(prompt)
    return {"follow_up_message": response_text.strip()}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
