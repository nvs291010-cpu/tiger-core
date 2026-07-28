# Ethical Hacking SecOps Lab

This workspace provides an isolated local lab for authorized web application security testing against **OWASP Juice Shop** from a dedicated **Kali Linux** attacker container.

## Contents

- `docker-compose.yml` - isolated lab network and containers
- `.cursorrules` - JARVIS ethical hacking guidance
- `agents/recon_agent.py` - automated recon script
- `logs/` - raw scan evidence
- `reports/` - markdown summaries

## Requirements

- Docker Desktop with Compose support

## Start the lab

From the workspace root:

```bash
docker compose up -d
```

Confirm the target is available:

- Juice Shop in browser: [http://localhost:3000](http://localhost:3000)

## Run recon

Execute the recon agent from inside the Kali container:

```bash
docker compose exec kali python3 /workspace/agents/recon_agent.py
```

Optional arguments:

```bash
docker compose exec kali python3 /workspace/agents/recon_agent.py --target juice-shop --port 3000
docker compose exec kali python3 /workspace/agents/recon_agent.py --scheme https
docker compose exec kali python3 /workspace/agents/recon_agent.py --wordlist /usr/share/wordlists/dirb/common.txt
```

## Output locations

- Nmap logs: `logs/nmap_<target>_<port>_<timestamp>.log`
- Gobuster logs: `logs/gobuster_<target>_<port>_<timestamp>.log`
- Summary reports: `reports/recon_summary_<target>_<port>_<timestamp>.md`

## Useful container access

Open a shell in Kali:

```bash
docker compose exec kali bash
```

From there you can run manual commands such as:

```bash
nmap -Pn -sV -p 3000 juice-shop
gobuster dir -u http://juice-shop:3000 -w /usr/share/wordlists/dirb/common.txt -q
curl http://juice-shop:3000
```

## Stop the lab

```bash
docker compose down
```

To remove containers, network state, and any anonymous volumes:

```bash
docker compose down -v
```

## Scope and safety

- Use this lab only for systems you own or are explicitly authorized to test.
- The included recon agent is limited to non-destructive enumeration.
- Map findings to OWASP Top 10 categories before attempting any manual validation.
