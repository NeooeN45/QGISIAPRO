# Security policy

## Reporting

Do not publish credentials, private datasets or exploit details in public issues. Use GitHub's private vulnerability reporting feature if available, or request a private contact through the repository without including sensitive details in that request.

Include the affected component/version, environment, reproducer using synthetic data, and impact. Do not test against services or data you do not own or have authorization to test.

## Deployment

The existing QGIS bridge is a local component. Keep it bound to loopback, retain authentication and permission checks, and do not expose it directly on the Internet. Generated scripts, external data and model outputs are untrusted; do not run unauthorized or destructive actions. External model use can transmit data and incur costs. Disable it for offline or sensitive tasks unless explicitly approved.

This policy describes current expectations, not a claim that the system has been independently audited or certified.
