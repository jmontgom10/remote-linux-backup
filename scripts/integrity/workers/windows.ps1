# The controller supplies a fixed worker implementation on the first line.
# Only the second line contains user filenames. It is decoded as JSON by C#.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$source = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::ReadLine()))
Add-Type -TypeDefinition $source -ReferencedAssemblies System.Web.Extensions.dll,System.Core.dll,System.dll
exit [BackupHash]::Main([string[]]@('ACTION', 'COUNT'))
