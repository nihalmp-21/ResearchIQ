# ResearchIQ — Presentation Content for Overleaf

Use each numbered section as a Beamer frame. Put the bullets on the slide and use the speaker notes when presenting. Replace the title-slide placeholders with your details.

## 1. ResearchIQ

**Multimodal, evidence-grounded research assistant**

- HCL Hackathon 2026
- Presented by [Name or team]
- [Institution] · [Date]

**Speaker notes.** ResearchIQ lets users upload research PDFs, ask questions across the collection, and trace answers back to specific pages or figures.

## 2. Problem and objective

- Research evidence is spread across text, tables, figures, and multiple papers.
- Finding a relevant passage and checking whether it supports an answer takes time.
- The goal is to return answers with traceable citations and state when the evidence is incomplete.

**Speaker notes.** The project focuses on helping the reader verify an answer. Each citation should lead back to evidence they can inspect in the source paper.

## 3. Architecture

```text
Indexing
PDF → Validate → Parse text, tables, figures → Chunk → Embed → Qdrant + SQLite

Question answering
Question → Refine → Dense + BM25 → RRF → Rerank → Check evidence
         → Generate claims → Validate citations → Answer + sources
```

**Speaker notes.** Indexing prepares the collection once. Question answering retrieves a focused set of passages from that collection. Qdrant stores vectors and SQLite stores paper and source metadata. Both are local.

## 4. PDF ingestion and indexing

- Validate incoming PDFs and detect duplicate uploads.
- Use Docling for layout-aware parsing and PyMuPDF as a fallback.
- Preserve text, table rows, figures, captions, and page metadata.
- Create smaller child chunks for search and retain parent context for evidence expansion.
- Encode searchable content with local BAAI/bge-small-en-v1.5 and persist 384-dimensional vectors in Qdrant.

**Speaker notes.** Child chunks make retrieval more precise. The parent lets us recover nearby explanations and definitions when a matching sentence alone is too short. The same embedding model encodes documents and incoming questions.

## 5. Hybrid retrieval

- Dense search finds passages with similar meaning.
- BM25 finds exact terms, names, and technical phrases.
- Reciprocal Rank Fusion combines the two ranked lists.
- BGE cross-encoder reranking scores the strongest candidates against the question.
- Evidence expansion can add surrounding context and related tables or figures.

**Speaker notes.** Dense and keyword search answer different matching needs. RRF combines their rankings without assuming their scores share a common scale. The reranker performs a more detailed comparison on a smaller candidate set. If the reranker is unavailable, the app can keep the fused ranking.

## 6. Answer generation and validation

- Check evidence sufficiency before calling the answer model.
- Send the question and source-tagged evidence to Gemini 3.5 Flash-Lite.
- Request a structured response containing an answer, claims, source IDs, and limitations.
- Validate citations and check whether cited passages support the claims and numbers.
- Retry with validation feedback, keep supported parts, or abstain when evidence is insufficient.

**Speaker notes.** Pydantic checks the response structure. Evidence and citation checks assess whether the statements are supported. If the model API is unavailable, the interface can still show the passages that were retrieved.

## 7. Generation code walkthrough

| File | Presentation explanation |
|---|---|
| `assistant.py` | Coordinates retrieval, evidence checks, generation, retries, and the final result. |
| `answer_generator.py` | Defines `Claim` and `AnswerOutput` and sends the evidence prompt to the model. |
| `prompt_templates.py` | Defines the task instructions and formats evidence with source IDs. |
| `llm_client.py` | Handles Gemini and Qwen requests, structured responses, and provider errors. |
| `visual_qa.py` | Sends original figures to the vision provider and adds its observations to the evidence. |
| `comparison.py` | Runs a grounded query for each requested comparison aspect, restricted to selected papers. |
| `__init__.py` | Marks the Python package. It contains no generation logic. |

**Speaker notes.** Trace the code from `ResearchAssistant.ask()` to `generate_answer()` and then to `ChatClient.complete_model()`. The result comes back through validation before Streamlit renders it.

## 8. Figure questions and paper comparisons

- For figure questions, send the original image with its caption and local context.
- Prefer Qwen for configured vision requests and use Gemini as a fallback.
- Mark image interpretations as model-derived evidence and preserve their paper and page references.
- Compare papers one aspect at a time, such as methodology, datasets, results, or limitations.

**Speaker notes.** A figure caption can omit details that appear in the image. Visual Q&A inspects the image and adds observations to the source set. For comparisons, explain differences in metrics and datasets before drawing conclusions across papers.

## 9. Demo sequence

1. Open **Paper Management** and show the two indexed papers.
2. In **Research Chat**, select the first paper and ask: “How many images and participants are in the benchmark?”
3. Open the evidence panel and show the page supporting the claim. The retrieved abstract shown in the app reports **167,286 images from 213 people**.
4. In **Paper Comparison**, select both papers and compare **Methodology** or **Datasets**.
5. If time permits, select an extracted figure and ask one question about it.

**Speaker notes.** Use the numbers as expected evidence for the demo. Confirm that the actual answer cites the passage before quoting the result. Start the server and load the reranker before presenting to avoid waiting for its first download.

## 10. Verified results

| Check | Observed result |
|---|---|
| Current demo collection | Two papers indexed |
| P001 · Learning to Reason over Long-Horizon Personal Visual Data | 105 stored chunk records |
| P002 · StreamJIT: Duplex inference for Timely Proactive Video Interaction | 75 stored chunk records |
| Latest recorded automated suite | 68 tests passed |
| Local embedding integration | A sample PDF produced six real 384-dimensional vectors and a query retrieved the source paper |
| Answer plumbing | The sample pipeline returned a page 1 citation with a scripted answer generator and reranker |
| Live provider checks | Gemini Flash-Lite returned structured text and interpreted a generated image. Qwen identified the image color in a separate live check. |

**Speaker notes.** The test suite and provider checks measure different things. The scripted pipeline test exercises retrieval-to-citation plumbing. The live provider checks verify the API connections. The live paper-level benchmark has yet to produce results.

## 11. Limitations and next steps

- Build a benchmark with at least 15 paper-verified questions and expected source pages.
- Measure retrieval quality, answer correctness, citation accuracy, and latency.
- Measure first-run model loading separately from warm-query latency.
- Verify the live figure, cross-paper comparison, and OCR paths on representative inputs.
- Run one active Streamlit process per embedded Qdrant directory.

**Closing line.** “ResearchIQ gives readers a way to search across papers, ask grounded questions, and inspect the exact evidence behind an answer.”

## Backup slide · Viva questions

| Question | Short answer |
|---|---|
| Why use both BM25 and dense retrieval? | BM25 helps with exact vocabulary. Dense retrieval helps with related meaning. RRF combines the ranked lists. |
| Why store the page number? | It lets the user verify a claim by opening the source at the cited page. |
| Does valid JSON guarantee accuracy? | JSON validation checks structure. Evidence and citation validation check support. |
| Why use local embeddings with a hosted answer model? | Indexing and search run locally with BGE. Gemini handles the generation stage. |
| What if Gemini fails? | The app can display the retrieved evidence and report that the answer service is unavailable. |
| What does the reranker do? | It evaluates the question and each candidate passage together, then reorders the strongest candidates. |

## References for the deck

- ResearchIQ project README and the `generation/`, `retrieval/`, `ingestion/`, and `guardrails/` source directories.
- Demo PDFs currently in Paper Management: `2612.15482v1.pdf` and `2612.15490v1.pdf`.
