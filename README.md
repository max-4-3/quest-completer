# Quest Completer

Automates completion of [Discord Quests](https://discord.com/ads/quests) outside the browser.
A Python rewrite of [aamiaa's script](https://gist.github.com/aamiaa/204cd9d42013ded9faf646fae7f89fbb) paired with TUI.

## Features

- Includes a TUI for monitoring active quests.
- Quest completion workflow runs in a standalone Python environment.
- Both `.env` and shell environment variable configurations are supported.

## Quick Start

### Environment Setup

Configure the required environment variables using **one** of the following methods:

**`.env` file (recommended)**

- copy `./.env.example` -> `./.env`
  ```bash
  cp -v .env.example .env
  ```
- fill `./.env` with token
  ```bash
  vim .env
  ```


**Shell environment variables**

- export variable directly in your shell:
  ```bash
  export TOKEN="your_token_here"
  ```
- make sure to remove the variable after running the application:
  ```bash
  unset TOKEN
  ```

### Run

- using `uv`:
```bash
uv run main.py
```

- using `pip` and a virtual environment:
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

## Notes and Disclaimer

- Never commit `.env` or expose your account token in logs, screenshots, or issues.
- Automating account actions may conflict with Discord's ToS. Use at your own risk.

## References

- API Documentation: [Discord Userdoccers](https://docs.discord.food/resources/quests)
- Original JavaScript Implementation: [aamiaa/CompleteDiscordQuest.md](https://gist.github.com/aamiaa/204cd9d42013ded9faf646fae7f89fbb)
