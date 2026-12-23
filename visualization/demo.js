// Synthetic snapshots only. Topic IDs stay fixed across the three queries.
const demo = (() => {
  const topics = [
    // Topic, L2 state, L3 passage, speaker, L4 title, day in May, optional surrounding messages.
    ["Archive policy", "Retain project exports for one year.", "Keep a full year of project exports in cold storage.", "Maya Chen", "Archive policy", 2],
    ["Design library", "The shared design library contains the approved components.", "The approved components are in the shared library under Design → Core UI.", "Jules Park", "Library walkthrough", 8],
    ["Launch email", "The launch email goes out after the first health check.", "Wait until the first health check passes before sending the launch email.", "Ada King", "Comms checklist", 12],
    ["Team offsite", "The planning offsite is booked for June 26.", "We have the studio for our planning day on June 26.", "Eli Hart", "Studio booking", 4],
    ["Research panel", "Six pilot customers agreed to interviews.", "All six pilot customers are happy to talk next week.", "Mae Rivera", "Research notes", 7],
    ["Release window", "The Atlas release window opens at 09:00 UTC on June 18.", "I booked the Atlas release window for June 18, from 09:00 to 11:00 UTC.", "Amir Rao", "Release calendar", 15, "Maya Chen|Do we have time for a rollback?", "Amir Rao|Yes, the second hour is reserved for that."],
    ["Backup storage", "Backups now go to the secondary region.", "The backup job writes to the secondary region as of this morning.", "Lea Wong", "Storage update", 5],
    ["Brand colors", "The secondary palette is approved for web use.", "The secondary colors are good to use on the website.", "Jules Park", "Brand review", 6],
    ["Orion handoff", "Lea takes over the migration after the handoff.", "Once I finish the export, Lea owns the rest of the Orion migration.", "Amir Rao", "Handoff notes", 14, "Lea Wong|I have the import scripts ready."],
    ["Pilot feedback", "Pilot users asked for a shorter onboarding flow.", "Most of the pilot group wanted fewer steps before the first project.", "Mae Rivera", "Pilot debrief", 8],
    ["Review board", "The design review board links to the latest mockups.", "Open the review board and follow the link to the mockups in the design folder.", "Jules Park", "Review agenda", 12],
    ["Orion migration", "Lea Wong owns the Orion migration through final cutover.", "Lea Wong is the owner for the Orion migration, all the way through cutover.", "Maya Chen", "Orion planning", 16, "Nora Bell|Who is coordinating the move after the export?", "Lea Wong|I’ll send out a progress note at the end of each day."],
    ["Hiring plan", "The next opening is for a product designer.", "We have room for one product designer in the next hiring round.", "Eli Hart", "Hiring review", 7],
    ["Pilot access", "Atlas pilot users get access two days before the public launch.", "Let’s invite the pilot group on June 16, two days before Atlas opens to everyone.", "Mae Rivera", "Pilot rollout", 13, "Ada King|I’ll send out the invites in the morning."],
    ["Import checks", "Every import needs a row count check.", "Compare the row count before and after every import.", "Lea Wong", "Import checklist", 6],
    ["Office hours", "Team office hours are on Thursdays.", "I moved team office hours to Thursday afternoons.", "Eli Hart", "Team calendar", 1],
    ["Cutover plan", "Lea coordinates the final Orion traffic switch.", "Lea will coordinate the Orion traffic switch once all the checks are green.", "Amir Rao", "Cutover review", 14],
    ["Support rota", "The weekend shift rotates between three teams.", "We’re rotating weekend support across all three teams.", "Nora Bell", "Rota update", 9],
    ["Atlas launch", "Atlas goes live on June 18, 2026 at 09:00 UTC.", "We’ve locked in June 18 at 09:00 UTC for the public launch of Atlas.", "Maya Chen", "Atlas planning sync", 18, "Jules Park|Can we put a firm launch date in the announcement?", "Ada King|Great, I’ll update the announcement and share it with the pilot group."],
    ["Design files", "The design review files are in the shared drive under Design / Reviews / June.", "I put all the design review files in the shared drive, under Design / Reviews / June.", "Jules Park", "Design standup", 17, "Ada King|Where should I look for the review files?", "Jules Park|Use the dated folder for the final exports."],
    ["Status page", "The status page will display the launch window.", "Please add the upcoming release window to the public status page.", "Nora Bell", "Status page notes", 11],
    ["Billing cycle", "Team invoices close on the last business day.", "Please send invoices by the last business day of the month.", "Eli Hart", "Billing reminder", 5],
    ["Access review", "Team leads review permissions every quarter.", "The quarterly access review is with each team lead.", "Maya Chen", "Access policy", 4],
    ["Launch support", "Nora covers the first four hours of the Atlas launch.", "I’ll cover Atlas support on launch day, June 18, from 09:00 to 13:00 UTC.", "Nora Bell", "Support handover", 16, "Maya Chen|Can you cover the first shift?", "Eli Hart|I can take the next four hours."],
    ["Mobile layouts", "The small screen layouts are ready for review.", "I uploaded the small screen layouts for review this morning.", "Jules Park", "Mobile review", 9],
    ["Data validation", "Amir checks the counts and reports to Lea.", "I’ll check the Orion row counts and send the results to Lea before cutover.", "Amir Rao", "Validation notes", 13],
    ["Newsletter", "The next edition features the research panel.", "We’ll feature the research panel in the June newsletter.", "Ada King", "Editorial meeting", 9],
    ["Asset exports", "Final image exports sit alongside the design files.", "Look in the June review folder next to the design files for the image exports.", "Ada King", "Asset checklist", 13],
    ["QA sign-off", "QA signs off after the final test pass.", "We can sign off as soon as the last round of tests finishes.", "Amir Rao", "QA notes", 11],
    ["Prototype links", "The review folder includes the interactive prototype.", "The design review folder has a link to the interactive prototype at the top.", "Jules Park", "Prototype demo", 12],
    ["Rollback plan", "Keep the previous deployment available for a day.", "Leave the previous deployment ready for rollback for 24 hours.", "Amir Rao", "Deployment plan", 10],
    ["Release notes", "The Atlas release notes will publish at launch on June 18.", "Publish the Atlas release notes when the launch starts on June 18.", "Ada King", "Publishing plan", 14, "Nora Bell|I’ll link them from the support page."],
    ["Migration updates", "Lea sends a daily Orion migration report.", "I’ll post the Orion migration report at the end of every day.", "Lea Wong", "Orion check-in", 14],
    ["Customer survey", "The survey closes at the end of June.", "Leave the customer survey open until June 30.", "Mae Rivera", "Survey timeline", 7],
    ["Typography", "The team chose a single typeface for the app.", "Let’s stick to one typeface throughout the app.", "Jules Park", "Type review", 5],
    ["Demo recording", "The product demo will be recorded in advance.", "We’re recording the demo a week before the launch.", "Ada King", "Demo schedule", 10],
    ["Team handbook", "New starters should read the handbook first.", "Please start with the team handbook on your first day.", "Eli Hart", "Welcome note", 12]
  ].map(([name, state, quote, speaker, source, day, before, after], i) => ({
    id: i + 1, name, state, quote, speaker, source,
    date: 'May ' + day + ', 2026',
    messages: [before?.split('|'), [speaker, quote], after?.split('|')].filter(Boolean)
  }))

  // These are the three tasks in one shared L1, each with linked L2 entries.
  const focusItems = [
    {name: 'Orion handoff', task: 'Confirm the Orion handoff.', links: [12, 9, 17]},
    {name: 'Atlas launch', task: 'Prepare the Atlas launch brief.', links: [19, 6, 24]},
    {name: 'Design review', task: 'Gather files for design review.', links: [20, 2, 11]}
  ]
  return {
    topics,
    focusItems,
    focus: 'Prepare the Atlas launch brief, confirm the Orion handoff and gather files for design review.',
    directory: [...new Set(focusItems.flatMap(item => item.links))],
    cases: [
      {
        query: 'When is the Atlas launch?', duration: 128,
        matches: [19, 6, 14, 24, 32], strengths: [.98, .89, .81, .76, .68],
        candidates: [3, 10, 21, 29, 36]
      },
      {
        query: 'Who owns the Orion migration?', duration: 164,
        matches: [12, 9, 17, 26, 33], strengths: [.95, .91, .86, .73, .61],
        candidates: [1, 15, 31, 23, 20, 7]
      },
      {
        query: 'Where are the design review files?', duration: 96,
        matches: [20, 2, 11, 30, 28], strengths: [.97, .85, .78, .69, .57],
        candidates: [4, 8, 25, 35, 16, 32, 13]
      }
    ]
  }
})()
