# Tasks test guide

Run the validation probes from PowerShell:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\test_tasks.ps1
```

The script checks an unsupported environment, runtime below 60 seconds, and a cost limit below $0.01. According to the supplied docs, the unsupported environment returns 400; compare other results against the documented ranges. If an invalid request unexpectedly creates a task, the script requests cancellation and stops.

To also create a structured-output task and an immediately cancelled task:

```powershell
.\test_tasks.ps1 -Live
```

These use `moss-fast`, a 60-second runtime limit, a $0.05 model-call limit, and example.com. They incur charges. The cost limit excludes browser time and traffic, calls already in progress may finish billing, and failed or cancelled tasks still bill. Check current credits first. This is a small work-sample probe, not a spending guarantee.

Inspect saved results under `results/tasks-*`. Check the final status, `result.output_text`, `result.output`, `verification.passed`, `error.code`, and all usage fields. `completed` does not by itself mean the structured answer passed verification. Cancellation may race with completion. A files request can return 409 while the task is active, or succeed if it already ended.

The PowerShell runner records API request latency and polling, not agent runtime performance. It lists files but does not download them. It does not test retention, provider keys, queue saturation, model comparisons, or deliberate timeouts. Do not claim those tests.
