export const styles = `
.subject-project {
  box-sizing: border-box;
  max-inline-size: 88rem;
  min-block-size: 100%;
  margin-inline: auto;
  padding: clamp(16px, 4vw, 40px);
  color: #172e2b;
  background: #f5f8f7;
  font: 0.95rem/1.45 system-ui, sans-serif;
}
.subject-project h1, .subject-project h2, .subject-project h3, .subject-project h4, .subject-project p {
  margin: 0;
}
.subject-project h1 { margin-block-end: 1rem; font-size: clamp(1.6rem, 3vw, 2.35rem); }
.subject-project .project-layout { display: grid; grid-template-columns: minmax(14rem, 19rem) minmax(0, 1fr); gap: 1rem; align-items: start; }
.subject-project .project-panels { display: grid; gap: 1rem; }
.subject-project .project-panel {
  display: grid; gap: .75rem; padding: 1rem; border: 1px solid #d0e0db;
  border-radius: .75rem; background: #fff; min-inline-size: 0;
}
.subject-project form { display: flex; flex-wrap: wrap; gap: .5rem; align-items: end; }
.subject-project label { display: grid; gap: .2rem; min-inline-size: 0; }
.subject-project input, .subject-project select, .subject-project button {
  box-sizing: border-box; padding: .38rem .55rem; border-radius: .4rem; border: 1px solid #93aba3;
  background: #fff; color: inherit; font: inherit; max-inline-size: 100%;
}
.subject-project input { inline-size: 15rem; }
.subject-project button { cursor: pointer; }
.subject-project button[type=submit], .subject-project button[aria-pressed=true] {
  background: #215f51; color: #fff; border-color: #215f51;
}
.subject-project button:disabled { opacity: .55; cursor: default; }
.subject-project ul { margin: 0; padding: 0; list-style: none; display: grid; gap: .55rem; }
.subject-project .project-records > li { display: grid; justify-items: start; gap: .4rem; border-block-start: 1px solid #dee9e5; padding-block: .65rem; }
.subject-project .project-path { overflow-wrap: anywhere; color: #3e5d55; max-inline-size: 100%; }
.subject-project .project-error { color: #912b23; }
@media (width < 56rem) { .subject-project .project-layout { grid-template-columns: minmax(0, 1fr); } }
`;
