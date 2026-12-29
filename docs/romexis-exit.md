# Romexis desktop exit

Install on one test PC first. Use the ordinary Windows account that runs
Romexis. The daily task must only close the local desktop using Planmeca
PMBridge. It must leave the server service and Principle Bridge running.
An absent client is a successful no-op. Ambiguous ownership, an unsupported
version or a client refusing to exit must fail without terminating a process.
Do not catch up during clinic hours after a missed run.
