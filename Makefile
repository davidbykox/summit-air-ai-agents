.PHONY: dev test live login prompt reset seed-reactivation lists release

# The text to paste into the agent. AGENT=reactivation for Demo 2's, HOST=n8n for n8n,
# CLIENT=<slug> for the demo built from clients/<slug>.yaml.
prompt:
	@uv run python -m prompt.build_prompt $(AGENT) $(if $(filter n8n,$(HOST)),--host n8n) $(if $(CLIENT),--client $(CLIENT))

dev:
	uv run --env-file .env uvicorn server:app_from_env --factory --port 8000 --no-access-log

test:
	uv run pytest

# Books real visits in the Jobber account `make login` chose.
live:
	uv run --env-file .env pytest tests/live -s

# One-time Jobber OAuth; saves the tokens to DB_PATH.
login:
	uv run --env-file .env python -m scripts.oauth_bootstrap

# Archives the last demo's records in Jobber and GHL and seeds a fresh week.
reset:
	uv run --env-file .env python -m scripts.reset

# Demo 2's fake quotes and past customers. Writes to Jobber; safe to run again.
seed-reactivation:
	uv run --env-file .env python -m scripts.seed_reactivation

# Demo 2: queues stale quotes and past customers in GHL. Sends nothing; safe to run again.
lists:
	uv run --env-file .env python -m scripts.build_lists

# Demo 2: moves approved quotes to Won, then starts today's batch. CAN SEND EMAIL
# (through GHL's published sequence); safe to run again.
release:
	uv run --env-file .env python -m reactivation.release
