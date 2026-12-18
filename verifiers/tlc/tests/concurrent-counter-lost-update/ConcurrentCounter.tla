---------------------- MODULE ConcurrentCounter ----------------------
EXTENDS Naturals
Proc == {1, 2}
VARIABLES x, pc, local
vars == <<x, pc, local>>
Init ==
    /\ x = 0
    /\ pc = [p \in Proc |-> "read"]
    /\ local = [p \in Proc |-> 0]
Read(p) ==
    /\ pc[p] = "read"
    /\ local' = [local EXCEPT ![p] = x]
    /\ pc' = [pc EXCEPT ![p] = "write"]
    /\ UNCHANGED x
Write(p) ==
    /\ pc[p] = "write"
    /\ x' = local[p] + 1
    /\ pc' = [pc EXCEPT ![p] = "done"]
    /\ UNCHANGED local
Next ==
    \E p \in Proc:
        \/ Read(p)
        \/ Write(p)
Spec == Init /\ [][Next]_vars
BothDone == \A p \in Proc: pc[p] = "done"
ExpectedTwo == BothDone => x = 2
=====================================================================
