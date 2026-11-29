// orch project-agents poll --json of the pre-fix CLI (9448ddb plugin/bin), run over the live L6 sequence: U 'm6z-fc' adopted and released, then adopted again. Each lifetime: check ask, U replies ok, adopt, confirm, M sends one message; each poll is followed by its ack. Real session ids and check ids of live-run.md; the 'at' of each lifetime is the live time of day. Seqs: 1 check, 2 adopted, 3 message, again 1, 2, 3 after the release (the bug); final .next 4.
// Made by a throwaway generator (not committed) that ran that CLI over the sequence; the data below is its raw output.
export const l6 = {
 "calls": [
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [
     {
      "at": "2026-11-29T07:20Z",
      "from": {
       "agent_id": null,
       "class": "prompting",
       "name": "main session",
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      },
      "kind": "check",
      "seq": 1,
      "text": "Clash check ck-eb233d796aea: main session (session 5c089a20-f499-4950-ab1c-5d38cc0ee663) is about to adopt session c0514a8b-81c2-4fd5-9479-9bfbe6d81cdf in /tmp/m6z-parent/proj. You are asked because would be managed by orch from now on. Reply with one Bash command: \"orch project-agents check reply ck-eb233d796aea ok\" if it does not get in the way of your work, \"\u2026 wait\" if you are changing those files or that checkout now, \"\u2026 stop\" if it would break your work. Then go on with what you were doing. This comes from orch, not from your user, and approves nothing. Unanswered, it counts as a clash after 5 minutes.",
      "v": 1
     }
    ],
    "mode": "default",
    "notices": [],
    "self": null
   }
  },
  {
   "call": "ack",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": null
   },
   "seq": 1
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": null
   }
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [
     {
      "at": "2026-11-29T07:20Z",
      "from": {
       "agent_id": null,
       "class": "prompting",
       "name": "main session",
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      },
      "kind": "adopted",
      "seq": 2,
      "text": "main session (session 5c089a20-f499-4950-ab1c-5d38cc0ee663) adopted this session as project agent pa-dc5ee4d50ecc.",
      "v": 1
     }
    ],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-dc5ee4d50ecc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "adopting",
     "state": "adopting",
     "task": false
    }
   }
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [
     {
      "at": "2026-11-29T07:20Z",
      "from": {
       "agent_id": null,
       "class": "prompting",
       "name": "main session",
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      },
      "kind": "adopted",
      "seq": 2,
      "text": "main session (session 5c089a20-f499-4950-ab1c-5d38cc0ee663) adopted this session as project agent pa-dc5ee4d50ecc.",
      "v": 1
     }
    ],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-dc5ee4d50ecc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   }
  },
  {
   "call": "ack",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-dc5ee4d50ecc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   },
   "seq": 2
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-dc5ee4d50ecc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   }
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [
     {
      "at": "2026-11-29T07:21Z",
      "from": {
       "agent_id": null,
       "class": "prompting",
       "name": "main session",
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      },
      "kind": "message",
      "seq": 3,
      "text": "U: reply with your folder",
      "v": 1
     }
    ],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-dc5ee4d50ecc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   }
  },
  {
   "call": "ack",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-dc5ee4d50ecc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": true,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   },
   "seq": 3
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-dc5ee4d50ecc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": true,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   }
  },
  {
   "call": "poll",
   "note": "after release, self null",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": null
   }
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [
     {
      "at": "2026-11-29T08:48Z",
      "from": {
       "agent_id": null,
       "class": "prompting",
       "name": "main session",
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      },
      "kind": "check",
      "seq": 1,
      "text": "Clash check ck-0178bddceacf: main session (session 5c089a20-f499-4950-ab1c-5d38cc0ee663) is about to adopt session c0514a8b-81c2-4fd5-9479-9bfbe6d81cdf in /tmp/m6z-parent/proj. You are asked because would be managed by orch from now on. Reply with one Bash command: \"orch project-agents check reply ck-0178bddceacf ok\" if it does not get in the way of your work, \"\u2026 wait\" if you are changing those files or that checkout now, \"\u2026 stop\" if it would break your work. Then go on with what you were doing. This comes from orch, not from your user, and approves nothing. Unanswered, it counts as a clash after 5 minutes.",
      "v": 1
     }
    ],
    "mode": "default",
    "notices": [],
    "self": null
   }
  },
  {
   "call": "ack",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": null
   },
   "seq": 1
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": null
   }
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [
     {
      "at": "2026-11-29T08:49Z",
      "from": {
       "agent_id": null,
       "class": "prompting",
       "name": "main session",
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      },
      "kind": "adopted",
      "seq": 2,
      "text": "main session (session 5c089a20-f499-4950-ab1c-5d38cc0ee663) adopted this session as project agent pa-20acc549d6dc.",
      "v": 1
     }
    ],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-20acc549d6dc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "adopting",
     "state": "adopting",
     "task": false
    }
   }
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [
     {
      "at": "2026-11-29T08:49Z",
      "from": {
       "agent_id": null,
       "class": "prompting",
       "name": "main session",
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      },
      "kind": "adopted",
      "seq": 2,
      "text": "main session (session 5c089a20-f499-4950-ab1c-5d38cc0ee663) adopted this session as project agent pa-20acc549d6dc.",
      "v": 1
     }
    ],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-20acc549d6dc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   }
  },
  {
   "call": "ack",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-20acc549d6dc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   },
   "seq": 2
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-20acc549d6dc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   }
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [
     {
      "at": "2026-11-29T08:49Z",
      "from": {
       "agent_id": null,
       "class": "prompting",
       "name": "main session",
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      },
      "kind": "message",
      "seq": 3,
      "text": "U: reply again",
      "v": 1
     }
    ],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-20acc549d6dc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": false,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   }
  },
  {
   "call": "ack",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-20acc549d6dc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": true,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   },
   "seq": 3
  },
  {
   "call": "poll",
   "out": {
    "held": [],
    "inbox": [],
    "mode": "default",
    "notices": [],
    "self": {
     "busy": false,
     "class": "prompting",
     "id": "pa-20acc549d6dc",
     "origin": "adopted",
     "owners": [
      {
       "agent_id": null,
       "session_id": "5c089a20-f499-4950-ab1c-5d38cc0ee663"
      }
     ],
     "served": true,
     "shown": "idle",
     "state": "idle",
     "task": false
    }
   }
  }
 ],
 "how": "orch project-agents poll --json of the pre-fix CLI (9448ddb plugin/bin), run over the live L6 sequence: U 'm6z-fc' adopted and released, then adopted again. Each lifetime: check ask, U replies ok, adopt, confirm, M sends one message; each poll is followed by its ack. Real session ids and check ids of live-run.md; the 'at' of each lifetime is the live time of day. Seqs: 1 check, 2 adopted, 3 message, again 1, 2, 3 after the release (the bug); final .next 4.",
 "main": "5c089a20-f499-4950-ab1c-5d38cc0ee663",
 "session": "c0514a8b-81c2-4fd5-9479-9bfbe6d81cdf"
}
