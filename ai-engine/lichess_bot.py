"""Compatibility entry point for commands saved before the package migration."""
from integrations.lichess.lichess_bot import main

if __name__ == "__main__":
    main()
