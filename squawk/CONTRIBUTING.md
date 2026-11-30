# Contributing to Squawk

Thank you for helping. A few things keep the project healthy for the long run.

## Before your first pull request
Squawk is offered under the AGPL-3.0 and, for companies that need it, a commercial license (see LICENSE and
COMMERCIAL.md). To keep that possible, every contributor agrees to the contributor terms below by opening a
pull request. Add a line to your first pull request saying: "I agree to the Squawk contributor terms."

**Contributor terms.** You confirm that you wrote the contribution or have the right to submit it, and you grant
Chad Peters · PXD2 a perpetual, worldwide, royalty-free, irrevocable license to use, change, sublicense and
relicense your contribution, including under commercial terms, alongside the open source licenses it is
published under. You keep the copyright in your contribution.

## How to contribute
- Run the tests before you send a change: `python -m unittest -v`
- New behaviour needs a test.
- Keep the hub dependency-free (Python standard library only). Optional extras, like Bluetooth, go behind an
  import inside the feature that needs them.
- Never commit keys, network addresses or personal information. Use neutral examples.
- Put the SPDX line at the top of new files: Apache-2.0 for building blocks, AGPL-3.0-or-later for the hub.

## Safety rules that are not up for change
- Agents only run jobs from their own local file; the hub never sends commands.
- Advisory mode never runs jobs or claims to control anything.
- Bluetooth Tags can never run jobs that need a spoken confirm.
