# Browser candidate seccomp provenance

`browser-seccomp.json` is the unmodified Playwright example from
https://raw.githubusercontent.com/microsoft/playwright/main/utils/docker/seccomp_profile.json
retrieved 2026-10-26. Upstream SHA-256:
`cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849`.
Copyright Microsoft Corporation; Apache License 2.0 is included in
`browser-seccomp.LICENSE`.

`provider/browser_adapter.py` derives a candidate-only profile by adding an
unconditional seccomp allowance for the `chroot` syscall. The container retains
`cap-drop ALL`: this permits Chromium to use chroot inside its own new user
namespace; it does not grant CAP_SYS_CHROOT in the container's outer namespace.
The kernel's normal permission checks still apply. The default syscall action
remains SCMP_ACT_ERRNO. `browser.apparmor` separately permits user namespaces
only for this named candidate profile; no global sysctl is modified.
