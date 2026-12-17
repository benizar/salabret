// Showing the available runtime must not rewrite a saved plan or an execution record.
export function devicePresentation(requested, cuda, frozen) {
  if (frozen) return {status:'recorded',choose:false,adapt:false};
  if (cuda === false) return requested === 'cuda'
    ? {status:'needsCpu',choose:false,adapt:true}
    : {status:'cpuOnly',choose:false,adapt:false};
  return {status:cuda === true ? 'choose' : 'unknown',choose:true,adapt:false};
}
