# Unattended observe-only day (Windows)

One command at 08:30, then the PC works alone until the report is written at about 15:45. It observes only: no paper
entry is possible and no order route exists. Claude is not needed at any point.

## Every trading day, 08:30

1. Connect the charger, open the lid, sign in to Windows. Create today's Upstox access token (after 03:30).
2. In your own PowerShell window, in the project folder:

   `python tools/observe_day.py start`

3. Read the checks, paste the token at the prompt (it stays invisible; right-click or Ctrl+Shift+V) and press Enter.
4. Wait for **STARTED**. Then close the window if you like and lock the screen with Windows+L.

**Never paste the token into a Claude chat**: chats are saved as plain text. If the command says NOT STARTED, nothing is
running and no token is stored; it names the reason.

In the evening: `python tools/observe_day.py status`

## What happens

| Time | Step |
| --- | --- |
| 09:00 | preparation; the engine starts when it is done, at the latest 09:08 |
| 10:30, 13:30 | planned disconnects |
| 11:45 | the engine is killed and recovered |
| 15:31 | candles are compared with Upstox, the report is written; repeated up to three times if Upstox does not answer |
| end | the token file and the scheduled task are deleted |

| Result | Where |
| --- | --- |
| short result | `runtime/observe-day/<day>/SUMMARY.md` |
| full report | `runtime/desk/validation/<day>/report.json` |
| messages, engine, preparation, validation | `workflow.log`, `engine.log`, `prepare.log`, `validation.log` beside the summary |

The first line of the summary is **VALIDATED**, **NOT VALIDATED** (with the failed tests) or **NO REPORT** (with the reason).

## The token

It is typed into a hidden prompt, checked with Upstox and handed to the background task in `runtime/observe-day/token.dpapi`.
Windows encrypts that file (DPAPI): only your Windows account on this PC can read it, which includes any program you run
yourself. It is deleted when the day ends, at `stop`, or if the start fails. It is never printed, logged, committed or put
on a command line. If the PC dies during the day the encrypted file remains until the next start, `stop` or report; a
standard token expires at 03:30 anyway.

An older token stored with `setx` or in the Windows environment settings lies unencrypted in the registry. This workflow
does not need it and ignores it. To remove it:

`[Environment]::SetEnvironmentVariable('UPSTOX_ACCESS_TOKEN', $null, 'User')`

## Power and Windows: minimum requirements

| Requirement | Why | Checked at start |
| --- | --- | --- |
| charger connected | on battery Windows may suspend background work | yes, required |
| lid open | closing it makes this PC sleep, whatever a program asks for | warning |
| stay signed in; locking is fine | the task has no stored password, so it runs only while you are signed in | no |
| no restart waiting | Windows Update could restart the PC | warning |

While it runs, the workflow asks Windows not to sleep; nothing in Windows is changed and screen locking stays on. To let the
lid be closed while plugged in, you may change that one setting yourself (undo: the same with 1 at the end):

`powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0; powercfg /setactive SCHEME_CURRENT`

A closed laptop can get hot; leave it open if in doubt.

## When something goes wrong

| What | What happens by itself | What you do |
| --- | --- | --- |
| internet drops | the feed reconnects; the gap is in the report | nothing |
| engine stops or hangs | restarted with recovery, with growing pauses up to 5 minutes | nothing |
| an unexpected error in the workflow | noted, and started again within 5 minutes; given up after about six errors | nothing |
| the workflow itself dies | Task Scheduler starts it again within 5 minutes; it continues the same observation | nothing |
| PC slept | it continues after waking; the log says how long it was suspended | open the lid, connect the charger |
| PC restarted or signed out | after you sign in again, the task starts within 5 minutes, until 18:00 | sign in; check `status` |
| token rejected during the day | the engine keeps trying | `stop`, then `start` with a new token |
| `status` says NOT ANSWERING | as above | after 10 minutes: `start` again |
| "NO REPORT" | the reason is in the summary | send the summary and `workflow.log` to Claude; both contain no token |

Any engine restart beyond the planned one, and any longer gap, ends the day as NOT VALIDATED. That is correct: repeat it on
another day. `start` after 09:10 works, but
cannot give a full pass. After `stop`, `start` on the same day continues the interrupted observation.

## Other commands

- `python tools/observe_day.py check`: the checks of the PC only. Useful the evening before.
- `python tools/observe_day.py simulate`: a rehearsal of about 7 minutes with synthetic data and a made-up token, in its own
  folder `runtime/observe-sim/`. It uses the real Task Scheduler, token hand-over, engine, disconnects, kill, recovery and
  report. `--crash` also kills the workflow itself. It ends with SIMULATION PASSED or FAILED.
- `python tools/observe_day.py stop`: end it, delete the task and the token.

## Not covered

No program can prevent a power cut with an empty battery, a forced restart, closing the lid or a long internet outage. The
simulation cannot show how the real feed behaves in market hours; that is what the real day is for.
