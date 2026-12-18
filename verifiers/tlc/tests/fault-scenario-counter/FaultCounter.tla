----------------------------- MODULE FaultCounter -----------------------------
EXTENDS Integers

VARIABLE count
FaultsEnabled == 0
MaxCount == 3

Init == count = 0
NormalStep == /\ count < MaxCount
              /\ count' = count + 1
FaultStep == /\ FaultsEnabled = 1
             /\ count > 0
             /\ count' = count - 2
Next == NormalStep \/ FaultStep
Spec == Init /\ [][Next]_<<count>>
Nonnegative == count >= 0

=============================================================================
