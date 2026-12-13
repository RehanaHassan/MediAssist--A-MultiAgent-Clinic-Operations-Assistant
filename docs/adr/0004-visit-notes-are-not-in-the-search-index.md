# Visit notes are not in the search index

The proposal put synthetic visit notes into the same ChromaDB index as the clinic FAQs and medicine leaflets. We keep them out. The search index holds only Reference Documents, which every role may read. Visit notes are reached only through the patient-records MCP tools, which check the caller's role and identity first. A shared index has no per-document access control. That means any general question, even from a Patient, could pull another patient's visit note into the answer and its citations.
