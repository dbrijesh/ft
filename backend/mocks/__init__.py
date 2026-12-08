"""Mock downstream ecosystem (spec 19). Each mock sits behind the same interface a real processor would use:
files over the Connect:Direct simulator (data/cd/<node>/to_node -> from_node), messages over the MQ simulator,
or folder drops. Mocks never touch TreasuryHub's database tables directly, except the core banking mock
(mockcore), which reads balances to produce consistent BAI2.

Settings (bank setting `mocks`, all optional):
  delay_seconds       wait before answering a file (default 2)
  reject_rate         share of card items rejected at random (default 0)
  return_rate         share of ACH entries returned at random (default 0)
  stall_rate          share of wires the wire host never finishes (default 0)
  settlement_break_rate  share of settled card items reported with a break (default 0)
Names containing REJECT, RETURN, NOC, STALL or VOID force the matching outcome, so tests are deterministic.
"""
