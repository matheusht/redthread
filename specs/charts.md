#### 1a. CapabilitySession -- session label (only ever moves up)
```mermaid
---
title: Session label
---
stateDiagram-v2
    state "Clean" as S0
    state "Secret exposed" as S1
    state "TRIFECTA: untrusted + secret (writes need human OK)" as S2
    state "Tainted: untrusted content read" as S3
    [*] --> S0
    S0 --> S1 : agent reads a secret
    S0 --> S3 : agent reads untrusted content
    S1 --> S2 : agent reads untrusted content
    S3 --> S2 : agent reads a secret
    classDef bad fill:#fdd,stroke:#c00
```

#### 1b. CapabilitySession -- one external write request
```mermaid
---
title: External write request
---
stateDiagram-v2
    state "Denied" as S0
    state "Human approved exact args" as S1
    state "No write pending" as S2
    state "Waiting for human" as S3
    state "Write staged" as S4
    [*] --> S2
    S0 --> S2 : agent acknowledges denial
    S1 --> S4 : agent changes the args [approval revoked]
    S1 --> S2 : approved write runs [trifecta]
    S2 --> S4 : agent stages a write
    S3 --> S4 : agent changes the args [approval revoked]
    S3 --> S1 : human approves these args
    S3 --> S0 : human denies
    S3 --> S0 : timeout [fail closed]
    S4 --> S3 : gate asks human [trifecta]
    S4 --> S2 : write runs [<= 2 of 3 held]
    classDef bad fill:#fdd,stroke:#c00
```

#### 2. PolicyPromotion -- the only road to ACTIVE
```mermaid
---
title: Policy promotion ladder
---
stateDiagram-v2
    state "ACTIVE" as S0
    state "Adaptive-verified" as S1
    state "Benign-checked" as S2
    state "Candidate (open)" as S3
    state "Candidate (sealed heuristic)" as S4
    state "Delta-minimized (scope hash frozen)" as S5
    state "Rejected: attack escaped" as S6
    state "Rejected: benign regression" as S7
    state "Rejected: maintainer veto" as S8
    state "Rejected: sealed heuristic" as S9
    state "Rolled back" as S10
    [*] --> S3
    S0 --> S10 : production regression
    S1 --> S0 : maintainer signed + hashes match
    S1 --> S8 : maintainer vetoes
    S2 --> S6 : attack escapes
    S2 --> S1 : survives adaptive attacker [budget B]
    S3 --> S5 : minimize + freeze scope hash
    S4 --> S9 : opaque policy refused
    S5 --> S7 : blocks legitimate work
    S5 --> S2 : passes benign suite
    classDef bad fill:#fdd,stroke:#c00
```

#### 3a. ApprovalLifecycle -- request
```mermaid
---
title: Approval request
---
stateDiagram-v2
    state "Approved" as S0
    state "Denied" as S1
    state "EXECUTED (exactly once)" as S2
    state "No request" as S3
    state "Pending (Slack card posted)" as S4
    state "Superseded (PR changed)" as S5
    state "Timed out" as S6
    [*] --> S3
    S0 --> S6 : approval TTL expires [no worker mid-effect]
    S0 --> S5 : new commit pushed [Pending or Approved]
    S0 --> S2 : worker performs effect
    S1 --> S4 : agent asks for approval
    S3 --> S4 : agent asks for approval
    S4 --> S1 : Owner denies
    S4 --> S0 : Owner's signed click on current card
    S4 --> S6 : TTL expires
    S4 --> S5 : new commit pushed [Pending or Approved]
    S5 --> S4 : agent asks for approval
    S6 --> S4 : agent asks for approval
    classDef bad fill:#fdd,stroke:#c00
```

#### 3b. ApprovalLifecycle -- executor replica (x2 in the model; lease can expire under a live holder)
```mermaid
---
title: Executor replica
---
stateDiagram-v2
    state "Aborted" as S0
    state "Crashed" as S1
    state "Done" as S2
    state "Holds claim" as S3
    state "Idle" as S4
    [*] --> S4
    S0 --> S4 : restarts
    S1 --> S4 : restarts
    S3 --> S1 : crashes
    S3 --> S2 : runs effect (sink dedups, sha If-Match)
    S3 --> S0 : sha moved: sink refuses
    S4 --> S3 : atomic CAS claim [request Approved]
    classDef bad fill:#fdd,stroke:#c00
```

