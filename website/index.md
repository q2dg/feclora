---
layout: default
title: Feclora
description: Fedora Live disk imaging, cloning, recovery and network deployment.
---
<link rel="icon" type="image/svg+xml" href="{{ '/assets/feclora-mark.svg' | relative_url }}">
<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
<main class="landing">
<header class="hero">
<a class="brand" href="{{ '/' | relative_url }}" aria-label="Feclora home"><picture><source media="(prefers-color-scheme: dark)" srcset="{{ '/assets/feclora-logo-dark.svg' | relative_url }}"><img src="{{ '/assets/feclora-logo.svg' | relative_url }}" alt="Feclora"></picture></a>
<p class="eyebrow">FEDORA LIVE · DISK IMAGING · DEPLOYMENT</p>
<h1>Clone, create images, restore and extract files — locally or across a network.</h1>
<p class="lead">Feclora is a Fedora Live appliance with a keyboard-first GTK interface for cloning disks and partitions, creating manifest-backed images, restoring local or remote targets, and extracting selected files.</p>
<div class="hero-actions"><a class="button button-primary" href="./GETTING-STARTED.html">Start with the safe first steps</a><a class="button button-secondary" href="./GUIDES.html">Browse all operator guides</a></div>
</header>
<section class="section" aria-labelledby="workflow-title"><p class="eyebrow">CHOOSE A TASK</p><h2 id="workflow-title">What would you like to do?</h2><div class="feature-grid">
<article class="feature"><img class="feature-visual" src="{{ '/assets/mockups/local-clone.svg' | relative_url }}" alt="Illustrative mockup of local and Live-to-Live cloning"><span class="feature-number">01 · CLONE</span><h3>Clone</h3><p>Copy a partition or disk locally, clone one disk to multiple local disks, or copy between two Live nodes.</p><a href="./GUIDES.html">Explore cloning workflows →</a></article>
<article class="feature"><img class="feature-visual" src="{{ '/assets/mockups/capture-wizard.svg' | relative_url }}" alt="Illustrative mockup of the image creation wizard"><span class="feature-number">02 · CREATE IMAGE</span><h3>Create image</h3><p>Create a partition or disk image in a local or remote repository. Use Partclone with RAW fallback, or QCOW2 for whole disks; optionally encrypt with a symmetric age passphrase.</p><a href="./WHOLE-DISK-CAPTURE.html">Create a disk image →</a></article>
<article class="feature"><img class="feature-visual" src="{{ '/assets/mockups/restore-wizard.svg' | relative_url }}" alt="Illustrative mockup of restore destination review"><span class="feature-number">03 · RESTORE IMAGE</span><h3>Restore image</h3><p>Restore partition or disk images to local targets or one/multiple Live or PXE clients, with interactive or unattended execution where supported.</p><a href="./WHOLE-DISK-RESTORE.html">Restore an image →</a></article>
<article class="feature"><img class="feature-visual" src="{{ '/assets/mockups/recovery-workflow.svg' | relative_url }}" alt="Illustrative mockup of read-only image browsing and file extraction"><span class="feature-number">04 · EXTRACT FILES</span><h3>Extract files from image</h3><p>Browse verified images read-only and recover selected files or directories from local or remote repositories.</p><a href="./GUIDES.html">Explore file recovery →</a></article>
</div></section>
<section class="status" aria-labelledby="status-title"><div><p class="eyebrow">IMPORTANT SCOPE</p><h2 id="status-title">Implemented software is not the same as release acceptance.</h2><p>Automated tests and static validation cover software behavior. They do not prove BIOS/UEFI boot, firmware behavior, destructive writes on physical disks, or interoperability with live storage services and real networks. Storage and filesystem support depends on the selected source and destination; consult the feature matrix before planning an operation.</p></div><a class="text-link" href="./FEATURE-MATRIX.html">Check features and compatibility →</a></section>
<section class="section links" aria-labelledby="learn-title"><p class="eyebrow">DOCUMENTATION</p><h2 id="learn-title">Find the right documentation</h2><ul>
<li><a href="./GETTING-STARTED.html">Getting started — first safe steps</a></li>
<li><a href="./GUIDES.html">Operator guides — illustrated procedures</a></li>
<li><a href="./FEATURE-MATRIX.html">Feature and compatibility matrix — what is supported</a></li>
<li><a href="./OPERATIONS.html">Operations — backup, upgrade and rollback</a></li>
<li><a href="./BUILD.html">Build and software validation — maintainer procedure</a></li>
<li><a href="./ROADMAP.html">Roadmap — remaining engineering work</a></li>
<li><a href="./AUDIT-FINDINGS.html">Audit findings and verification log — review scope, evidence and open findings</a></li>
<li><a href="./GUIDES.html#engineering-references">Engineering references — implementation contracts</a></li>
</ul></section>
<footer class="landing-footer"><span>Feclora · Fedora Live imaging and deployment</span><a href="https://github.com/q2dg/feclora">Source code ↗</a></footer>
</main>
