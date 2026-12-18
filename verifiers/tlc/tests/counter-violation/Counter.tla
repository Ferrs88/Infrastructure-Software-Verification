----------------------------- MODULE Counter -----------------------------
EXTENDS Naturals
VARIABLE x
Init == x = 0
Next == IF x < 3 THEN x' = x + 1 ELSE x' = 0
Spec == Init /\ [][Next]_<<x>>
NeverTwo == x # 2
============================================================================
