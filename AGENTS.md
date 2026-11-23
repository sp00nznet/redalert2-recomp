# Build and packaging work

Read CONTRIBUTING.md and NOTICE.md before changing this project.
Keep game files, generated game code, logs, and local paths out of Git and Docker images.
Use building/ for game input, build output, and logs.
Keep development tools and caches outside building/.
Use dist/ for finished builds. Use UTC for new timestamps.

Keep the existing native build commands working.
Use the pinned Docker tools and SDKs for portable packages.
Run the relevant tests after changes. Report tests that need another machine.
Do not claim that a compiled package passed gameplay tests.

Preserve user files and existing packages.
Do not change game behavior or test baselines to make packaging tests pass.
Do not publish packages or images without a user request.
