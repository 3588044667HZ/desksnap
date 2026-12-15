param(
    [string]$Title = "DeskSnap Fixture"
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$form = New-Object System.Windows.Forms.Form
$form.Text = $Title
$form.Width = 460
$form.Height = 420
$form.StartPosition = "CenterScreen"

$lblName = New-Object System.Windows.Forms.Label
$lblName.Text = "Name:"
$lblName.Location = New-Object System.Drawing.Point(16, 20)
$lblName.AutoSize = $true
$form.Controls.Add($lblName)

$txtName = New-Object System.Windows.Forms.TextBox
$txtName.Name = "txtName"
$txtName.AccessibleName = "Name input"
$txtName.Location = New-Object System.Drawing.Point(110, 16)
$txtName.Width = 220
$form.Controls.Add($txtName)

$btnGreet = New-Object System.Windows.Forms.Button
$btnGreet.Name = "btnGreet"
$btnGreet.Text = "Greet"
$btnGreet.Location = New-Object System.Drawing.Point(340, 14)
$btnGreet.Width = 80
$form.Controls.Add($btnGreet)

$lblGreeting = New-Object System.Windows.Forms.Label
$lblGreeting.Name = "lblGreeting"
$lblGreeting.Text = "Waiting for greeting"
$lblGreeting.Location = New-Object System.Drawing.Point(110, 54)
$lblGreeting.AutoSize = $true
$form.Controls.Add($lblGreeting)

$chkAgree = New-Object System.Windows.Forms.CheckBox
$chkAgree.Name = "chkAgree"
$chkAgree.Text = "Agree to terms"
$chkAgree.Location = New-Object System.Drawing.Point(110, 90)
$chkAgree.AutoSize = $true
$form.Controls.Add($chkAgree)

$lblColor = New-Object System.Windows.Forms.Label
$lblColor.Text = "Color:"
$lblColor.Location = New-Object System.Drawing.Point(16, 128)
$lblColor.AutoSize = $true
$form.Controls.Add($lblColor)

$cboColor = New-Object System.Windows.Forms.ComboBox
$cboColor.Name = "cboColor"
$cboColor.AccessibleName = "Color"
$cboColor.DropDownStyle = [System.Windows.Forms.ComboBoxStyle]::DropDownList
$cboColor.Location = New-Object System.Drawing.Point(110, 124)
$cboColor.Width = 160
[void]$cboColor.Items.Add("Red")
[void]$cboColor.Items.Add("Green")
[void]$cboColor.Items.Add("Blue")
$cboColor.SelectedIndex = 0
$form.Controls.Add($cboColor)

$txtNote = New-Object System.Windows.Forms.TextBox
$txtNote.Name = "txtNote"
$txtNote.AccessibleName = "Notes"
$txtNote.Multiline = $true
$txtNote.Location = New-Object System.Drawing.Point(110, 164)
$txtNote.Width = 310
$txtNote.Height = 70
$form.Controls.Add($txtNote)

$btnDialog = New-Object System.Windows.Forms.Button
$btnDialog.Name = "btnDialog"
$btnDialog.Text = "Open Dialog"
$btnDialog.Location = New-Object System.Drawing.Point(110, 250)
$btnDialog.Width = 110
$form.Controls.Add($btnDialog)

$btnReset = New-Object System.Windows.Forms.Button
$btnReset.Name = "btnReset"
$btnReset.Text = "Reset"
$btnReset.Location = New-Object System.Drawing.Point(230, 250)
$btnReset.Width = 80
$form.Controls.Add($btnReset)

$lblStatus = New-Object System.Windows.Forms.Label
$lblStatus.Name = "lblStatus"
$lblStatus.Text = "Ready"
$lblStatus.Location = New-Object System.Drawing.Point(110, 295)
$lblStatus.AutoSize = $true
$form.Controls.Add($lblStatus)

$btnGreet.Add_Click({
    $name = $txtName.Text.Trim()
    if ($name -eq "") { $name = "World" }
    $lblGreeting.Text = "Hello, $name"
    $lblStatus.Text = "Greeted"
})
$btnReset.Add_Click({
    $txtName.Text = ""
    $txtNote.Text = ""
    $chkAgree.Checked = $false
    $cboColor.SelectedIndex = 0
    $lblGreeting.Text = "Waiting for greeting"
    $lblStatus.Text = "Reset done"
})
$btnDialog.Add_Click({
    $result = [System.Windows.Forms.MessageBox]::Show(
        $form,
        "Continue with this action?",
        "Confirm Action",
        [System.Windows.Forms.MessageBoxButtons]::YesNo,
        [System.Windows.Forms.MessageBoxIcon]::Question
    )
    $lblStatus.Text = "Dialog result: $result"
})

[void]$form.ShowDialog()
