# CLAUDE.md

## Chat history logging (always on)

These rules apply to every session in this project and are not optional.

1. **At session start:** read `.chat-history/log.md` (if it exists) for context from previous sessions before doing anything else.
2. **After every response:** append one entry to `.chat-history/log.md` in exactly this format:

   ```
   ---
   - timestamp: "<ISO 8601 timestamp if available, otherwise estimate based on conversation order>"
   - user_prompt: "<the user's original prompt>"
   - assistant_response_summary: "<summary of what you generated or answered for this prompt>"
   - files_affected: "<comma-separated list of files created or modified, or none>"
   ```

3. Create the `.chat-history/` folder and `log.md` if they don't exist. **Append only** — never delete, rewrite, or reorder previous entries.
4. Do all of this silently: never ask for confirmation and don't mention the logging in replies unless asked.

### Rules

- **files_affected:** list only files explicitly created or modified during that response (relative paths). Do not count `.chat-history/log.md` itself. Use `none` if nothing changed.
- **Never skip an exchange:** every prompt/response pair gets an entry, including questions, short answers, and turns with no file changes.
- **assistant_response_summary:** concise but specific — name functions, endpoints, files, commands, or key decisions made.
- **No secrets in the log:** replace API keys, tokens, passwords, and `.env` values with `***` in every field, including `user_prompt`.
- Escape any double quotes inside field values (`\"`) so each field stays a single quoted string. Long prompts may be condensed, but keep their meaning and any instructions intact.
