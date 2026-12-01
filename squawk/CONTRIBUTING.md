# Contributing to Pitcher

Thank you for helping. A few things keep the project healthy for the long run.

## License of contributions
Pitcher is MIT licensed. By opening a pull request you confirm you wrote the contribution or have the right
to submit it, and you agree it is published under the MIT License.

## How to contribute
- Run the tests before you send a change: `python -m unittest -v`
- New behaviour needs a test.
- Keep the hub dependency-free (Python standard library only). Optional extras, like Bluetooth, go behind an
  import inside the feature that needs them.
- Never commit keys, network addresses or personal information. Use neutral examples.
- Put `SPDX-License-Identifier: MIT` at the top of new files.

## Safety rules that are not up for change
- Agents only run jobs from their own local file; the hub never sends commands.
- Bluetooth Tags can never run jobs that need a spoken confirm.
