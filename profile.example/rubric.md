# Fit rubric (used to score each posting 0-100)

Edit this to describe who you are and what you want. The screening model
reads it for every posting; jobs under RUNNER_MIN_SCORE (default 40) are skipped.

Candidate: Alex Doe - MS Computer Science, graduating 05/2027.
Background: 3 years backend SWE; ML coursework and projects in computer vision and LLMs.

## Target roles
Machine learning engineer, applied scientist, AI engineer, research engineer
(early career). Generic SWE, analytics-only data roles, sales/PM roles are out.

## Experience gate
Roles requiring 0-3 years of experience, including new-grad and unlisted.
Anything explicitly requiring 4+ years, or titled Senior/Staff/Principal/Lead, is out.

## Score: 0-100 = realistic likelihood of landing the role
- Role/domain fit (0-35): your core area = full marks; adjacent ML = partial.
- Seniority match (0-25): new-grad or 0-2 yrs = full; "1-3 years"/unlisted = ~18.
- Degree fit (0-15): full by default; a PhD requirement is a red flag, not a deduction.
- Company/team competitiveness (0-15): weigh attainability, not only brand.
- Logistics (0-10): location and start date compatible = full.

Anchors: 85-100 exceptional; 60-84 strong; 40-59 a stretch; <40 skip.

Score low (below 40): frontend roles built on a framework not in your CV;
research roles that need a PhD or publications (also flag requires_phd).

## Boosts (add up to +10; never above 100)
- +5: H-1B cap-exempt employers (universities, university hospitals, non-profit research labs).
- +5: the posting says new grad, early career, or 0-3 years of experience.

## Red flags (never lower the score)
snake_case strings such as requires_phd, no_sponsorship, contract_role.
