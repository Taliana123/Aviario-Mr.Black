document.querySelectorAll("[data-bird-form]").forEach((form) => {
  const birthDate = form.querySelector("[data-birth-date]");
  const estimatedAge = form.querySelector("[data-estimated-age]");
  const ageInput = estimatedAge.querySelector("input");
  const agePreview = form.querySelector("[data-age-preview]");
  const ageOutput = form.querySelector("[data-age-output]");

  const calculateAge = (value) => {
    const [year, month, day] = value.split("-").map(Number);
    const birth = new Date(year, month - 1, day);
    const today = new Date();
    if (birth > today) return "La fecha no puede ser futura";

    let months = (today.getFullYear() - year) * 12 + today.getMonth() - (month - 1);
    if (today.getDate() < day) months -= 1;
    if (months <= 0) return "Menos de 1 mes";

    const years = Math.floor(months / 12);
    const remainingMonths = months % 12;
    if (years && remainingMonths) {
      return `${years} ${years === 1 ? "año" : "años"} y ${remainingMonths} ${remainingMonths === 1 ? "mes" : "meses"}`;
    }
    if (years) return `${years} ${years === 1 ? "año" : "años"}`;
    return `${remainingMonths} ${remainingMonths === 1 ? "mes" : "meses"}`;
  };

  const updateAge = () => {
    const hasBirthDate = Boolean(birthDate.value);
    estimatedAge.hidden = hasBirthDate;
    ageInput.disabled = hasBirthDate;
    agePreview.hidden = !hasBirthDate;
    if (hasBirthDate) ageOutput.textContent = calculateAge(birthDate.value);
  };

  birthDate.addEventListener("input", updateAge);
  birthDate.addEventListener("change", updateAge);
  updateAge();

  form.querySelectorAll("[data-upload]").forEach((input) => {
    input.addEventListener("change", () => {
      const feedback = input.closest("label").querySelector("[data-upload-feedback]");
      const count = input.files.length;
      if (!count) {
        feedback.textContent = input.multiple ? "Sin archivos seleccionados." : "Sin archivo seleccionado.";
      } else if (input.multiple) {
        feedback.textContent = `${count} ${count === 1 ? "foto seleccionada" : "fotos seleccionadas"}.`;
      } else {
        feedback.textContent = input.files[0].name;
      }
    });
  });
});
