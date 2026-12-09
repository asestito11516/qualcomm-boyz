# React station communication demo

Build the frontend from the repository root with npm --prefix frontend run build.
Start the following commands in separate terminals:

    teststation node --role executor --config config/communication-demo/cluster.json --data-dir data/communication-demo
    teststation node --role monitor --config config/communication-demo/cluster.json --data-dir data/communication-demo
    teststation node --role triage --config config/communication-demo/cluster.json --data-dir data/communication-demo
    teststation node --role reasoner_reporter --config config/communication-demo/cluster.json --data-dir data/communication-demo
    teststation serve --config config/communication-demo --port 8018

Open [Station Communication](http://127.0.0.1:8018/station-communication) and
click **Run simulated test**. Look for **Three handoffs verified** and
**Alternate address used**. Each sender shows the address that returned
the ACK for the next role's message.

The local demo uses separate ports and databases. Each preferred loopback
address has no listener, so the processes fall back to their alternate
addresses. For a physical demo, use your lab configuration, restart the
four roles with the current code, and disconnect a preferred link before
starting the test.
