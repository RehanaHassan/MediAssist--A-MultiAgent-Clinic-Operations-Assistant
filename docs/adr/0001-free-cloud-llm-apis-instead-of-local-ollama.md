# Free cloud LLM APIs instead of local Ollama

The proposal said the agents would run on a local Ollama model (Qwen / Gemma). We run them on free-tier cloud APIs instead: Groq as the main provider (Llama 3.3 70B, then Qwen3 32B when that model's quota runs out), with Google Gemini Flash as the backup. The development laptop has 8 GB RAM, which only fits a ~3B local model, and that model is too weak for reliable tool calling across three agents. Everything must stay free, which both providers' free tiers allow. The data is synthetic, so sending it to a cloud API raises no privacy issue. Embeddings still run locally with a small multilingual Sentence Transformers model, because it is light enough for a CPU and has no rate limits.

## Considered Options

- **Local Ollama only (the proposal's plan)**: rejected because the hardware can't run a model good enough for tool calling.
- **Groq main + local Ollama backup**: an earlier plan, dropped because the user decided no LLM should run locally.
- **Gemini main + Groq backup**: rejected because one chat message makes 3–4 LLM calls, so Groq's speed and larger free quota matter more than Gemini's slightly better answers and Roman Urdu.

## Consequences

Free-tier rate limits are a project risk. The LLM layer must fall back between models and providers automatically, and evaluation runs should cache responses.
