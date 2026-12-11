// File slots show the chosen file name; the form says it is working while files upload.
document.querySelectorAll(".slot input[type=file]").forEach((input) => {
  const slot = input.closest(".slot");
  const name = slot.querySelector(".file-name");
  const update = () => {
    const file = input.files && input.files[0];
    name.textContent = file ? file.name : name.dataset.empty;
    slot.classList.toggle("has-file", Boolean(file));
  };
  input.addEventListener("change", update);
  update();
});

document.querySelectorAll("form[data-busy]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    const button = event.submitter;
    if (!button) return;
    setTimeout(() => {
      button.disabled = true;
      button.textContent = form.dataset.busy + "…";
    }, 0);
  });
});
