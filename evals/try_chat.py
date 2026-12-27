"""python -m evals.try_chat https://your-app "first message" "second message" ...

Prints one conversation as a fresh vegetarian user in Bengaluru who is allergic to peanuts.
"""
import sys

from .client import ApiUser


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    _, base, *messages = sys.argv
    user = ApiUser(base, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    for message in messages:
        turn = user.chat(message)
        print(f"\n> {message}\n{turn['reply']}\n  [{turn['done']['mode']}, {turn['done']['tool_calls']} tool calls]")


if __name__ == "__main__":
    main()
