// Мод «правила коммита»: движок не просит модель добавлять Co-Authored-By в коммит и подпись в PR (docs/process/work-journals-and-commits.md п.8).
// Строку, если она всё же появится, отклоняет git commit-msg (tools/git/hooks/commit-msg, ставит /ones-core:setup).

import type { On } from 'claude-code'

/** Атрибуция коммита и PR — пустая, остальные виды — движку; обработчик один: движок берёт один на событие в модуле. */
export function serveCommitRules (on: On) {
  on('attribution.text', async ($, e, next) => (e.kind === 'commit' || e.kind === 'pr' ? { text: '' } : next(e)))
}
