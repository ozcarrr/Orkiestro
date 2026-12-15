"""Seed splits. dev is for development and tuning; test is frozen and reported."""
DEV = list(range(1, 21))        # seeds 1-20
TEST = list(range(101, 151))    # seeds 101-150
SPLITS = {"dev": DEV, "test": TEST}
