async (page, input) => {
  const body = page.locator('body');
  const overlay = page.locator('.cdk-overlay-container');
  const text = value => page.getByText(value, {exact: true});
  const url = 'https://staging.principle.dental/' + input.slug +
    '/patients/' + input.patient + '/account/invoices/' + input.invoice;
  if (page.url() !== url) await page.goto(url);
  await text('Payment').waitFor({state:'visible'});
  await page.locator('input[type=password]').waitFor({state:'hidden'});
  const verify = async () => {
    if (page.url() !== url || !(await body.innerText()).includes(input.name) ||
        !(await body.innerText()).includes(input.reference)) throw Error('Identity mismatch');
  };
  await verify();
  const trace = page.context().tracing;
  await trace.start({screenshots:true, snapshots:true, sources:false});
  try {
    const {step, amount, note, balance} = input;
    if (step.startsWith('reverse')) {
      const row = text(note).locator('xpath=ancestor::*[.//mat-icon[normalize-space(.)="more_vert"]][1]');
      const contents = await row.innerText();
      if (!contents.includes('$' + amount + '.00') || !contents.includes('Direct Deposit') ||
          !contents.includes('SUCCESS')) throw Error('Wrong transaction');
      await row.locator('mat-icon').filter({hasText:'more_vert'}).click();
      await overlay.getByText('Delete',{exact:true}).click();
      await overlay.getByText('Delete Transaction',{exact:true}).waitFor();
      await verify();
      await overlay.getByRole('button',{name:'Delete',exact:true}).click();
    } else {
      await text('Payment').click();
      await overlay.getByText('Manual',{exact:true}).click();
      await overlay.locator('input[formcontrolname=amount]').fill(String(amount));
      await overlay.locator('input[formcontrolname=description]').fill(note);
      await overlay.locator('mat-select').nth(1).click();
      await page.getByRole('option',{name:'Direct Deposit',exact:true}).click();
      const submit = overlay.getByRole('button',{name:'Submit',exact:true});
      const received = await overlay.locator('[formcontrolname=dateReceived]').inputValue();
      if (!received || !(await overlay.innerText()).includes('Maximum $' + balance + '.00'))
        throw Error('Missing date or unexpected balance');
      if (step === 'excess') {
        const disabled = await submit.isDisabled();
        const message = await overlay.innerText();
        await overlay.getByRole('button',{name:'Cancel',exact:true}).click();
        return {disabled,message,received};
      }
      await verify();
      if (!await submit.isEnabled()) throw Error('Payment unavailable');
      await submit.click();
    }
    await page.waitForTimeout(4000);
    return {invoice:(await body.innerText()).split('Subtotal').pop().slice(0,190)};
  } finally {
    await trace.stop({path:input.trace});
  }
}
