---
layout: default
title: Getting started
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

<main class="guide-page">
  <header class="guide-intro">
    <p class="eyebrow">FIRST STEPS</p>
    <h1>Use Feclora safely</h1>
    <p>Feclora runs as a temporary Fedora Live appliance. Choose the task you need, follow its dedicated guide and verify the result before relying on it.</p>
    <div class="guide-note"><strong>Destructive operations:</strong> restore and clone overwrite their destination. Practise with disposable media and identify every device by model, capacity and stable identifiers—not by <code>/dev/sdX</code> alone.</div>
  </header>

  <section class="section">
    <h2>Before operating</h2>
    <ol>
      <li>Obtain the ISO from a trusted source and verify its published SHA-256, if available.</li>
      <li>Boot the Live system and select the interface language. Feclora is a focused GTK appliance, not a general-purpose desktop.</li>
      <li>Configure networking only for workflows that need a remote repository, Server/Client deployment or PXE.</li>
      <li>Store images and manifests in an explicitly selected repository; the Live session is ephemeral.</li>
    </ol>
    <p><a href="./BUILD.html">Build, boot and validate the Live ISO →</a></p>
  </section>

  <section class="section">
    <h2>Choose a workflow</h2>
    <ul>
      <li><a href="./GUIDES.html">Operator guides</a> — capture, restore, cloning, repositories, network deployment and recovery.</li>
      <li><a href="./REMOTE-REPOSITORIES.html">Repository setup</a> — provider configuration, access and limitations.</li>
      <li><a href="./WHOLE-DISK-CAPTURE.html">Whole-disk capture</a> and <a href="./WHOLE-DISK-RESTORE.html">whole-disk restore</a> — detailed procedures and verification.</li>
      <li><a href="./DEPLOYMENT-SETUP.html">Server/Client deployment</a> and <a href="./PXE-UNATTENDED.html">PXE</a> — separate network workflows with additional trust and safety requirements.</li>
    </ul>
  </section>

  <section class="section">
    <h2>Know the boundaries</h2>
    <p>Use the <a href="./FEATURE-MATRIX.html">feature and compatibility matrix</a> for implemented scope, limitations and verification status. Use <a href="./OPERATIONS.html">operational lifecycle</a> for backup, upgrade, interrupted-job recovery and rollback.</p>
    <p>For release evidence beyond automated checks, follow the <a href="./MAINTAINER-ACCEPTANCE.html">maintainer acceptance checklist</a>. Illustrations in the operator guides are mockups, not runtime screenshots or acceptance evidence.</p>
  </section>
</main>
