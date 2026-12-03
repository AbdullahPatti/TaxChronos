import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# The Gemini client needs a key to construct; no test makes a real call.
os.environ.setdefault("GOOGLE_API_KEY", "test-key")
os.environ["GROQ_API_KEY"] = ""  # keeps the Groq fallback off: tests never call a real API
