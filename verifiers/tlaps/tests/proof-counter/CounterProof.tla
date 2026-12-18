--------------------------- MODULE CounterProof ---------------------------
EXTENDS Naturals

Increment(x) == x + 1

THEOREM IncrementIsPositive == \A n \in Nat : Increment(n) > 0
PROOF BY DEF Increment

=============================================================================
