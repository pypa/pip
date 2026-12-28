# Security Policy

## Reporting a Vulnerability

Before submitting a security report, search pip's
[issues](https://github.com/pypa/pip/issues?q=is%3Aissue) and
[pull requests](https://github.com/pypa/pip/pulls?q=is%3Apr).
If the problem is already public, do not report it again.

Please read the guidelines on reporting security issues [on the
official website](https://www.python.org/dev/security/) for
instructions on how to report a security-related problem to
the Python Security Response Team responsibly.

To reach the response team, email `security at python dot org`.

Pip relies on the Python Security Response Team (PSRT) to triage
and respond to security reports. PSRT members balance security
work against many other responsibilities, so please be thoughtful
about the time and attention your report requires. Reports that
repeatedly disregard this policy may be rejected regardless of
technical merit.

## Wheel installation

Pip downloads a wheel
([binary distribution](https://packaging.python.org/en/latest/specifications/binary-distribution-format/))
by saving it as a file in the target directory, and installs a
wheel by unpacking it into the target environment.

Because Python's import system is dynamic, pip cannot guarantee that
installing a wheel will not execute third-party code.

Unexpected execution of wheel code or writes outside the target
directory should still be reported. Whether a report identifies a
pip vulnerability depends on the cause.

## Reducing code execution risks

To further reduce risk, you can keep standard-library files and
directories unwritable by the account running pip, and use
`python -P -m pip install ...`
([`-P`](https://docs.python.org/3/using/cmdline.html#cmdoption-P)
requires Python 3.11+; use `-I` on older Python). This avoids
prepending the scripts directory or current directory to the import
path. Only install wheels from sources you trust.

## What is not a pip vulnerability

Due to the design of the Python packaging ecosystem, pip has no way
to know whether an index or a package is malicious, and packages can
run code both while being built and after being installed. The
following are not pip vulnerabilities:

- A malicious or compromised package index.
- A malicious package. Building a package from source runs the build
  tool the package itself chooses
  ([PEP 517](https://peps.python.org/pep-0517/)). Once installed,
  its code can run whenever Python runs in that environment.
  Report malicious packages on PyPI through its
  [malware reporting process](https://pypi.org/security/).
- An attacker who already controls the machine pip runs on. Anyone
  who can change pip's command line, environment variables,
  configuration, or cache can already make pip install anything.

A bug in a step that already runs arbitrary code is also not a
vulnerability and can be reported as a normal bug on the
[issue tracker](https://github.com/pypa/pip/issues). Any ideas
for improving the security of these processes can be reported
as feature requests.

## Vendored libraries

Pip ships its own copies of its dependencies in `pip/_vendor`. A
vulnerability in one of them is not a vulnerability in pip unless
pip's use of the library is affected. Report the library's bug to
that library's project.

Updates to vendored libraries, including security fixes, are
defined in pip's [release process](https://pip.pypa.io/en/stable/development/release-process/#release-cadence).
