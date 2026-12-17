#!/usr/bin/env node
// web-test run v1.26 — CLI entry-point
// Source: https://github.com/Nikolay-Shirokov/cc-1c-skills
/**
 * CLI runner for 1C web client automation.
 *
 * Architecture: `start` launches browser + HTTP server in one process.
 * `exec`, `shot`, `stop` send requests to the running server.
 *
 * Usage:
 *   node src/run.mjs start <url>            — launch browser, connect to 1C, serve requests
 *   node src/run.mjs run <url> <file|->     — autonomous: connect, execute script, disconnect
 *     start/run: --user=<name> [--password=<pwd>] — log in as that infobase user
 *     start/run: --web [--login=<file>] [--ready=<css>] — a web page, not 1C (web-pages.md)
 *   node src/run.mjs exec <file|->          — run script against existing session
 *   node src/run.mjs shot [file]            — take screenshot
 *   node src/run.mjs stop                   — logout + close browser
 *   node src/run.mjs status                 — check session
 *   node src/run.mjs sessions               — list live sessions
 *     start/exec/shot/stop/status: --session=<name> — named session (default: "default")
 *   node src/run.mjs test <dir|file>... [--url]  — run regression tests
 *   node src/run.mjs play <slides.mjs> --out=<mp4> [--no-narration] [--music=<preset|file>] — slides video without 1C (record + narrate)
 *   node src/run.mjs preview <slides.mjs> [--out-dir=]  — a PNG per slide step + checks
 *
 * Внутренности живут в cli/: util, session, exec-context, server,
 * commands/{start,run,exec,shot,stop,status,test,slides}, test-runner/*.
 */
import { createRequire } from 'module';
import { dirname } from 'path';
import { fileURLToPath } from 'url';
import { usage, die } from './cli/util.mjs';
import {
  resolveCredentials, clearCredentialEnv, USER_ENV, PASSWORD_ENV,
} from './cli/credentials.mjs';
import { expandSecretRef } from './cli/secret-ref.mjs';

const [,, cmd, ...rawArgs] = process.argv;

// dev_core: без пакета playwright любая команда падала трассировкой Node (ERR_MODULE_NOT_FOUND) — справка
// без команды и подсказка установки; модули с playwright грузятся только после проверки
if (!['start', 'run', 'exec', 'shot', 'stop', 'status', 'sessions', 'test', 'play', 'preview'].includes(cmd)) usage();
try {
  createRequire(import.meta.url).resolve('playwright');
} catch {
  die(`Не установлен пакет playwright (Node). Установите: cd "${dirname(fileURLToPath(import.meta.url))}" `
    + '&& npm install && npx playwright install chromium');
}
const browser = await import('./browser.mjs');
const { cmdStart } = await import('./cli/commands/start.mjs');
const { cmdRun } = await import('./cli/commands/run.mjs');
const { cmdExec } = await import('./cli/commands/exec.mjs');
const { cmdShot } = await import('./cli/commands/shot.mjs');
const { cmdStop } = await import('./cli/commands/stop.mjs');
const { cmdStatus } = await import('./cli/commands/status.mjs');
const { cmdSessions } = await import('./cli/commands/sessions.mjs');
const { cmdPlay, cmdPreview } = await import('./cli/commands/slides.mjs');
const { cmdTest } = await import('./cli/commands/test.mjs');
// Everything after `--` belongs to `test` hooks and must not be parsed as runner flags.
const sep = rawArgs.indexOf('--');
const mainArgs = sep === -1 ? rawArgs : rawArgs.slice(0, sep);

const flags = {
  noRecord: mainArgs.includes('--no-record'),
  // `test` has its own per-test --timeout=ms — parse the exec bound only where it applies.
  execTimeoutMs: (cmd === 'run' || cmd === 'exec') ? parseExecTimeoutMs(mainArgs) : undefined,
};
const args = mainArgs.filter(a => !a.startsWith('--'));

// Value of a --name=value flag (first occurrence), undefined when absent. Bare words are
// positional arguments, so every valued flag uses this form.
function flagValue(name, argv = mainArgs) {
  const a = argv.find(x => x.startsWith(`--${name}=`));
  return a === undefined ? undefined : a.slice(name.length + 3);
}

// Named browser sessions. `run` and `test` open their own browser and have no session file;
// `sessions` lists all of them, so a filter there would only hide entries.
const sessionFlag = flagValue('session');
if (sessionFlag !== undefined) {
  if (cmd === 'sessions') die('sessions lists all live sessions; --session= is not used');
  if (!['start', 'exec', 'shot', 'stop', 'status'].includes(cmd)) {
    die('--session= is accepted only by start, exec, shot, stop, status');
  }
}
if (mainArgs.includes('--session')) die('--session= requires a name: --session=<name>');

// Unknown options on session commands would otherwise be dropped and the command would
// silently act on `default` (e.g. a typo `--sesion=orders` before `stop`).
const SESSION_COMMANDS = ['start', 'exec', 'shot', 'stop', 'status', 'sessions'];
if (SESSION_COMMANDS.includes(cmd)) {
  const KNOWN = [
    '--session=', '--user=', '--password=', '--no-record',
    '--timeout=', '--timeout-min=', '--web', '--login=', '--ready=',
    '--no-preserve-clipboard',
  ];
  const unknown = mainArgs.find(a => a.startsWith('--')
    && !KNOWN.some(k => (k.endsWith('=') ? a.startsWith(k) : a === k)));
  if (unknown) die(`Unknown option: ${unknown}`);
}

// A session name is a flag, never a positional. Without this, `stop orders` would silently
// stop the default session (possibly another task's) instead of the one the caller meant.
const MAX_POSITIONAL = { start: 1, exec: 1, shot: 1, stop: 0, status: 0, sessions: 0 };
const POSITIONAL_HINT = {
  start: 'start takes one URL; use --session=<name> for a named session',
  exec: 'exec takes one file; use --session=<name> for a named session',
  shot: 'shot takes one file; use --session=<name> for a named session',
  stop: 'stop takes no arguments; use --session=<name>',
  status: 'status takes no arguments; use --session=<name>',
  sessions: 'sessions takes no arguments',
};
if (MAX_POSITIONAL[cmd] !== undefined && args.length > MAX_POSITIONAL[cmd]) {
  die(POSITIONAL_HINT[cmd]);
}

// --web: the session opens a web page instead of 1C (an adjacent system, a video without 1C)
const webOpts = (cmd === 'start' || cmd === 'run') && mainArgs.includes('--web')
  ? { login: flagValue('login'), ready: flagValue('ready') } : null;

// Login for start/run: the flag wins over the environment per field. `--web` ignores env
// credentials, so a globally exported WEB_TEST_USER cannot break a web-page run. The pair is
// cleared before dispatch: no child (Chromium, ffmpeg) may inherit it.
// dev_core: в реестре пароль лежит ссылкой ${ИМЯ} — иначе в 1С уходил её текст и вход отклонялся без объяснения
let userFlag;
let passwordFlag;
try {
  userFlag = expandSecretRef(flagValue('user'));
  passwordFlag = expandSecretRef(flagValue('password'));
} catch (e) {
  die(e.message);
}
const login = resolveCredentials({
  user: userFlag,
  password: passwordFlag,
  env: (cmd === 'start' || cmd === 'run') && !webOpts ? process.env : {},
});
clearCredentialEnv(process.env);

if (cmd === 'start' || cmd === 'run') {
  // An empty user usually means an unset shell variable — refuse rather than fall back to
  // the publication's user unnoticed. An empty password is legitimate.
  if (login.user === '') die(`${login.userSource} is empty`);
  if (login.password !== undefined && login.user === undefined) {
    if (login.passwordSource === PASSWORD_ENV) {
      die(`${PASSWORD_ENV} requires --user= or ${USER_ENV}`);
    }
    die(webOpts
      ? '--password= requires --user='
      : `--password= requires --user= or ${USER_ENV}`);
  }
}
if (webOpts && login.user !== undefined) die('--user= is for 1C; on a web page log in by hand in the window, or --login=<file> saved by web.saveLogin');
if (!webOpts && (flagValue('login') !== undefined || flagValue('ready') !== undefined)) die('--login= / --ready= go with --web');

// Clipboard preservation: default ON. Disabled by --no-preserve-clipboard CLI flag
// or WEB_TEST_PRESERVE_CLIPBOARD=0 env. cmdTest may further disable via config.
const preserveClipboard = !mainArgs.includes('--no-preserve-clipboard')
  && process.env.WEB_TEST_PRESERVE_CLIPBOARD !== '0';
browser.setPreserveClipboard(preserveClipboard);

function parseExecTimeoutMs(argv) {
  const DEFAULT_MS = 30 * 60 * 1000;
  // setTimeout turns anything above 2^31-1 (Infinity included) into 1 ms — a bound that large
  // would kill the script at once instead of never.
  const MAX_MS = 2147483647;
  const check = (ms, source) => {
    if (!Number.isFinite(ms) || ms <= 0 || ms > MAX_MS) {
      die(`Invalid ${source}: expected a positive number of ms up to ${MAX_MS} `
        + `(--timeout=<ms>, --timeout-min=<min>, WEB_TEST_EXEC_TIMEOUT_MS=<ms>)`);
    }
    return Math.round(ms);
  };
  const ms = flagValue('timeout', argv);
  if (ms !== undefined) return check(Number(ms), `--timeout=${ms}`);
  const min = flagValue('timeout-min', argv);
  if (min !== undefined) return check(Number(min) * 60 * 1000, `--timeout-min=${min}`);
  const env = process.env.WEB_TEST_EXEC_TIMEOUT_MS;
  if (env) return check(Number(env), `WEB_TEST_EXEC_TIMEOUT_MS=${env}`);
  return DEFAULT_MS;
}

// dev_core: строки списков и формы — данные базы: только база pd: none/masked (personal-data-masked-from-1c);
// после разбора аргументов скилла: его отказы — раньше; --web — не база 1С; без адреса отказ даст сам скилл
if (['start', 'run', 'test'].includes(cmd) && !webOpts) {
  const target = cmd === 'test' ? rawArgs.find(a => a.startsWith('--url='))?.slice(6) : args[0];
  if (cmd === 'test' || target) {
    const { pdRefusal } = await import('./cli/pd-gate.mjs');
    const why = pdRefusal(target);
    if (why) die(why);
  }
}

switch (cmd) {
  case 'start':    await cmdStart(args[0], { ...login, session: sessionFlag }, webOpts); break;
  case 'run':      await cmdRun(args[0], args[1], flags.execTimeoutMs, login, webOpts); break;
  case 'exec':     await cmdExec(args[0], { ...flags, session: sessionFlag }); break;
  case 'shot':     await cmdShot(args[0], sessionFlag); break;
  case 'stop':     await cmdStop(sessionFlag); break;
  case 'status':   await cmdStatus(sessionFlag); break;
  case 'sessions': await cmdSessions(); break;
  case 'test':     await cmdTest(rawArgs); break;
  case 'play':     await cmdPlay(args[0], flagValue('out'), { narrate: !rawArgs.includes('--no-narration'), music: flagValue('music') ?? undefined }); break;
  case 'preview':  await cmdPreview(args[0], flagValue('out-dir')); break;
  default:       usage();
}
