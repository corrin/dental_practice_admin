---
name: chat-promotion
description: Check whether a chat answer can become a tested report and a disposable private PR.
---

Run from the repository root with the development .env. This costs model tokens. The app
executes trusted generated code during chat and synthetic tests during preparation. Use a
trusted developer account. The review prompts guard the candidate run and publication.

    uv run python -m skills.chat-promotion.rehearse

This uses the configured model and the local fake Principle. For an explicitly authorised
live read, append `--production YYYY-MM-DD` for a day with completed visits. Staging is stale.
Use `--zone Area/City` for a practice outside the synthetic day's Pacific/Auckland zone.
Keep the terminal private. The temporary data directory under ADMIN_DATA_ROOT is removed
on exit. The check calls the ChatKit server and application operations directly. To check
the browser separately run `uv run pytest -m smoke tests/smoke/test_pages_actually_launch.py`.

1. Compare chat with the independent full-day read. Expect a single successful, complete
   draft and one count per patient with a completed appointment. An empty or partial
   result after a page error fails the check. Investigate retries even if the count agrees.
2. Review source, input schema, title, description and tests. Check for patient data,
   secrets, writes, missing pages and incorrect day boundaries. Press Enter to stop or
   type `test` to run the candidate and save it in isolation.
3. Compare the saved candidate's result with the independent count. Stop with Enter unless
   a real private review is authorised. Type `publish` only after checking every file.
   This creates a real GitHub PR, checks the three files, closes it unmerged and deletes
   the branch. The closed PR remains visible. Never approve or schedule this rehearsal.
4. If interrupted during submission, inspect the private repository for the temporary
   review and its review branch. Verify ownership and head before closing unmerged
   and deleting only that branch. Do not resubmit blindly.

For automated coverage run `uv run pytest tests/test_warning_evidence.py tests/test_saved_scripts.py`
and `uv run pytest -m e2e tests/e2e/test_save_script.py` separately.
