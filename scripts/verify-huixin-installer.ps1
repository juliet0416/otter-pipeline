param([Parameter(Mandatory = $true)][string]$InstallerPath)

$ErrorActionPreference = 'Stop'
$signature = Get-AuthenticodeSignature -LiteralPath $InstallerPath
if ($signature.Status -ne 'Valid' -or -not $signature.TimeStamperCertificate) {
  throw "Invalid or un-timestamped installer signature: $($signature.Status)"
}
$publisher = $signature.SignerCertificate.GetNameInfo('SimpleName', $false)
if ($publisher -cne $env:HUIXIN_WINDOWS_PUBLISHER) { throw "Unexpected installer publisher" }
if ((Get-Item -LiteralPath $InstallerPath).VersionInfo.ProductVersion -cne $env:HUIXIN_VERSION) {
  throw "Unexpected installer version"
}
Write-Host "Verified Authenticode signer: $($signature.SignerCertificate.Subject)"
