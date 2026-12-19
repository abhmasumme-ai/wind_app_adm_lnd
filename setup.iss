#define AppName "Dark Mulling System"
#define AppVersion "1.0.0"
#define AppPublisher "Dark Mulling System"
#ifndef SourceDir
  #error SourceDir must be provided to the Inno Setup compiler
#endif

[Setup]
AppId={{8E887D92-4C5B-4A82-A03D-5FAFC8F438EA}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\DarkMullingSystem
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\downloads
OutputBaseFilename=DarkMullingSystemSetup
PrivilegesRequired=lowest
SetupLogging=yes
ArchitecturesInstallIn64BitMode=x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=app_icon.ico

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: ".env,.venv\*,.vscode\*,__pycache__\*,downloads\*,installer\*,logs\*,config.json,users.json,service_keys.json,*.pyc"
Source: "{#SourceDir}\config.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\installer\app_icon.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\installer\installer_image.bmp"; Flags: dontcopy
Source: "{#SourceDir}\installer\progress_track.png"; Flags: dontcopy
Source: "{#SourceDir}\installer\progress_fill.png"; Flags: dontcopy
Source: "{#SourceDir}\installer\button_border.png"; Flags: dontcopy

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{sys}\wscript.exe"; Parameters: "//B //Nologo ""{app}\launch.vbs"""; WorkingDir: "{app}"; IconFilename: "{app}\app_icon.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{sys}\wscript.exe"; Parameters: "//B //Nologo ""{app}\launch.vbs"""; WorkingDir: "{app}"; Tasks: desktopicon; IconFilename: "{app}\app_icon.ico"

[Code]
function CreateRoundRectRgn(
  nLeftRect, nTopRect, nRightRect, nBottomRect,
  nWidthEllipse, nHeightEllipse: Integer
): LongWord;
external 'CreateRoundRectRgn@gdi32.dll stdcall';

function SetWindowRgn(hWnd: Integer; hRgn: LongWord; bRedraw: Bool): Integer;
external 'SetWindowRgn@user32.dll stdcall';

function DwmSetWindowAttribute(
  hWnd: Integer;
  dwAttribute: Cardinal;
  var pvAttribute: Integer;
  cbAttribute: Cardinal
): Integer;
external 'DwmSetWindowAttribute@dwmapi.dll stdcall';

function SendMessage(
  hWnd: Integer;
  Msg: Cardinal;
  wParam, lParam: LongWord
): LongWord;
external 'SendMessageW@user32.dll stdcall';

const
  ProgressBarWidth = 548;
  ProgressBarHeight = 12;
  ProgressBarTop = 519;
  ProgressLabelTop = 493;
  ButtonSurfaceColor = $00090705;
  ButtonCyanColor = $00FFE500;

var
  InstallerImage: TBitmapImage;
  InstallButtonBorder: TBitmapImage;
  InstallButton: TLabel;
  InstallButtonCaption: TLabel;
  CancelInstallButtonBorder: TBitmapImage;
  CancelInstallButton: TLabel;
  CancelInstallButtonCaption: TLabel;
  FinishButtonBorder: TBitmapImage;
  FinishButton: TLabel;
  FinishButtonCaption: TLabel;
  CancelConfirmedByCustomButton: Boolean;
  InstallProgressTrack: TBitmapImage;
  InstallProgressFill: TBitmapImage;
  ProgressLabel: TNewStaticText;
  CornerPreference: Integer;

procedure InstallButtonOnClick(Sender: TObject);
begin
  InstallButton.Enabled := False;
  InstallButtonCaption.Enabled := False;
  WizardForm.NextButton.Enabled := True;
  WizardForm.NextButton.Visible := True;
  SendMessage(WizardForm.NextButton.Handle, $00F5, 0, 0);
  WizardForm.NextButton.Visible := False;
end;

procedure CancelInstallButtonOnClick(Sender: TObject);
begin
  if MsgBox(
    'Are you sure you want to cancel the installation?',
    mbConfirmation,
    MB_YESNO
  ) <> IDYES then
    Exit;

  CancelConfirmedByCustomButton := True;
  try
    WizardForm.CancelButton.Enabled := True;
    WizardForm.CancelButton.Visible := True;
    SendMessage(WizardForm.CancelButton.Handle, $00F5, 0, 0);
  finally
    WizardForm.CancelButton.Visible := False;
    CancelConfirmedByCustomButton := False;
  end;
end;

procedure CancelButtonClick(
  CurPageID: Integer;
  var Cancel, Confirm: Boolean
);
begin
  if CancelConfirmedByCustomButton then
  begin
    Cancel := True;
    Confirm := False;
    Exit;
  end;

  Cancel :=
    MsgBox(
      'Are you sure you want to cancel the installation?',
      mbConfirmation,
      MB_YESNO
    ) = IDYES;
  Confirm := False;
end;

procedure FinishButtonOnClick(Sender: TObject);
begin
  WizardForm.NextButton.OnClick(WizardForm.NextButton);
end;

procedure InitializeButtonBorder(BorderImage: TBitmapImage);
begin
  BorderImage.Parent := WizardForm;
  BorderImage.Stretch := True;
  BorderImage.PngImage.LoadFromFile(
    ExpandConstant('{tmp}\button_border.png')
  );
end;

procedure SetRoundedButtonBounds(
  BorderImage: TBitmapImage;
  ButtonPanel: TLabel;
  ButtonCaption: TLabel;
  X, Y, Width, Height: Integer
);
begin
  BorderImage.Left := ScaleX(X - 4);
  BorderImage.Top := ScaleY(Y - 4);
  BorderImage.Width := ScaleX(Width + 8);
  BorderImage.Height := ScaleY(Height + 8);
  ButtonPanel.Left := ScaleX(X);
  ButtonPanel.Top := ScaleY(Y);
  ButtonPanel.Width := ScaleX(Width);
  ButtonPanel.Height := ScaleY(Height);
  ButtonCaption.Left := ScaleX(X);
  ButtonCaption.Top := ScaleY(Y + 7);
  ButtonCaption.Width := ScaleX(Width);
  ButtonCaption.Height := ScaleY(16);
end;

procedure ShowInstallerControls(PageID: Integer);
begin
  if WizardSilent then
    Exit;

  WizardForm.NextButton.Visible := False;
  WizardForm.BackButton.Visible := False;
  WizardForm.CancelButton.Visible := False;
  WizardForm.OuterNotebook.Visible := False;
  WizardForm.InnerNotebook.Visible := False;
  WizardForm.InnerPage.Visible := False;
  WizardForm.MainPanel.Visible := False;
  WizardForm.Bevel.Visible := False;
  WizardForm.PageNameLabel.Visible := False;
  WizardForm.PageDescriptionLabel.Visible := False;

  InstallButton.Visible :=
    (PageID = wpWelcome) or (PageID = wpReady);
  InstallButtonCaption.Enabled := InstallButton.Enabled;
  InstallButtonCaption.Visible := InstallButton.Visible;
  InstallButtonBorder.Visible := InstallButton.Visible;
  CancelInstallButton.Visible :=
    (PageID = wpWelcome) or (PageID = wpReady) or
    (PageID = wpInstalling);
  CancelInstallButton.Enabled := CancelInstallButton.Visible;
  CancelInstallButtonCaption.Visible := CancelInstallButton.Visible;
  CancelInstallButtonCaption.Enabled := CancelInstallButton.Enabled;
  CancelInstallButtonBorder.Visible := CancelInstallButton.Visible;
  FinishButton.Visible := PageID = wpFinished;
  FinishButtonCaption.Visible := FinishButton.Visible;
  FinishButtonBorder.Visible := FinishButton.Visible;
  InstallProgressTrack.Visible :=
    (PageID = wpInstalling) or (PageID = wpFinished);
  InstallProgressFill.Visible :=
    (PageID = wpInstalling) or (PageID = wpFinished);
  ProgressLabel.Visible :=
    (PageID = wpInstalling) or (PageID = wpFinished);
  InstallProgressTrack.Top := ScaleY(ProgressBarTop);
  InstallProgressFill.Top := ScaleY(ProgressBarTop);
  InstallProgressTrack.Height := ScaleY(ProgressBarHeight);
  InstallProgressFill.Height := ScaleY(ProgressBarHeight);
  ProgressLabel.Top := ScaleY(ProgressLabelTop);
  SetRoundedButtonBounds(
    InstallButtonBorder, InstallButton, InstallButtonCaption,
    372, 545, 88, 30
  );
  if PageID = wpInstalling then
  begin
    SetRoundedButtonBounds(
      CancelInstallButtonBorder, CancelInstallButton, CancelInstallButtonCaption,
      478, 545, 88, 30
    );
  end
  else
  begin
    SetRoundedButtonBounds(
      CancelInstallButtonBorder, CancelInstallButton, CancelInstallButtonCaption,
      478, 545, 88, 30
    );
  end;
  SetRoundedButtonBounds(
    FinishButtonBorder, FinishButton, FinishButtonCaption,
    478, 545, 88, 30
  );

  InstallerImage.BringToFront;
  InstallButtonBorder.BringToFront;
  CancelInstallButtonBorder.BringToFront;
  FinishButtonBorder.BringToFront;
  InstallButton.BringToFront;
  CancelInstallButton.BringToFront;
  FinishButton.BringToFront;
  InstallButtonCaption.BringToFront;
  CancelInstallButtonCaption.BringToFront;
  FinishButtonCaption.BringToFront;
  InstallProgressTrack.BringToFront;
  InstallProgressFill.BringToFront;
  ProgressLabel.BringToFront;
end;

procedure InitializeWizard;
begin
  ExtractTemporaryFile('installer_image.bmp');
  ExtractTemporaryFile('progress_track.png');
  ExtractTemporaryFile('progress_fill.png');
  ExtractTemporaryFile('button_border.png');

  WizardForm.BorderStyle := bsNone;
  WizardForm.Color := ButtonSurfaceColor;
  WizardForm.Width := ScaleX(602);
  WizardForm.Height := ScaleY(602);
  WizardForm.Position := poScreenCenter;

  CornerPreference := 1;
  DwmSetWindowAttribute(
    WizardForm.Handle, 33, CornerPreference, SizeOf(CornerPreference)
  );

  if not WizardSilent then
  begin
    WizardForm.NextButton.Visible := False;
    WizardForm.BackButton.Visible := False;
    WizardForm.CancelButton.Visible := False;
    WizardForm.OuterNotebook.Visible := False;
    WizardForm.InnerNotebook.Visible := False;
    WizardForm.InnerPage.Visible := False;
    WizardForm.MainPanel.Visible := False;
    WizardForm.Bevel.Visible := False;
    WizardForm.PageNameLabel.Visible := False;
    WizardForm.PageDescriptionLabel.Visible := False;
    WizardForm.WizardBitmapImage.Visible := False;
    WizardForm.WizardBitmapImage2.Visible := False;
    WizardForm.WizardSmallBitmapImage.Visible := False;
  end;

  InstallerImage := TBitmapImage.Create(WizardForm);
  InstallerImage.Parent := WizardForm;
  InstallerImage.Left := 0;
  InstallerImage.Top := 0;
  InstallerImage.Width := WizardForm.ClientWidth;
  InstallerImage.Height := WizardForm.ClientHeight;
  InstallerImage.Stretch := True;
  InstallerImage.Bitmap.LoadFromFile(
    ExpandConstant('{tmp}\installer_image.bmp')
  );

  InstallButtonBorder := TBitmapImage.Create(WizardForm);
  InitializeButtonBorder(InstallButtonBorder);

  InstallButton := TLabel.Create(WizardForm);
  InstallButton.Parent := WizardForm;
  InstallButton.Caption := '';
  InstallButton.Alignment := taCenter;
  InstallButton.AutoSize := False;
  InstallButton.Color := ButtonSurfaceColor;
  InstallButton.Font.Color := ButtonCyanColor;
  InstallButton.Font.Name := 'Segoe UI';
  InstallButton.Font.Size := 9;
  InstallButton.Font.Style := [fsBold];
  InstallButton.Transparent := True;
  InstallButton.ShowAccelChar := False;
  InstallButton.StyleElements := [];
  InstallButton.Cursor := crHandPoint;
  InstallButton.OnClick := @InstallButtonOnClick;

  InstallButtonCaption := TLabel.Create(WizardForm);
  InstallButtonCaption.Parent := WizardForm;
  InstallButtonCaption.Caption := 'Install';
  InstallButtonCaption.Alignment := taCenter;
  InstallButtonCaption.AutoSize := False;
  InstallButtonCaption.Color := ButtonSurfaceColor;
  InstallButtonCaption.Font.Color := ButtonCyanColor;
  InstallButtonCaption.Font.Name := 'Segoe UI';
  InstallButtonCaption.Font.Size := 9;
  InstallButtonCaption.Font.Style := [fsBold];
  InstallButtonCaption.Transparent := True;
  InstallButtonCaption.ShowAccelChar := False;
  InstallButtonCaption.StyleElements := [];
  InstallButtonCaption.Cursor := crHandPoint;
  InstallButtonCaption.OnClick := @InstallButtonOnClick;

  CancelInstallButtonBorder := TBitmapImage.Create(WizardForm);
  InitializeButtonBorder(CancelInstallButtonBorder);

  CancelInstallButton := TLabel.Create(WizardForm);
  CancelInstallButton.Parent := WizardForm;
  CancelInstallButton.Caption := '';
  CancelInstallButton.Alignment := taCenter;
  CancelInstallButton.AutoSize := False;
  CancelInstallButton.Color := ButtonSurfaceColor;
  CancelInstallButton.Font.Color := ButtonCyanColor;
  CancelInstallButton.Font.Name := 'Segoe UI';
  CancelInstallButton.Font.Size := 9;
  CancelInstallButton.Font.Style := [fsBold];
  CancelInstallButton.Transparent := True;
  CancelInstallButton.ShowAccelChar := False;
  CancelInstallButton.StyleElements := [];
  CancelInstallButton.Cursor := crHandPoint;
  CancelInstallButton.OnClick := @CancelInstallButtonOnClick;

  CancelInstallButtonCaption := TLabel.Create(WizardForm);
  CancelInstallButtonCaption.Parent := WizardForm;
  CancelInstallButtonCaption.Caption := 'Cancel';
  CancelInstallButtonCaption.Alignment := taCenter;
  CancelInstallButtonCaption.AutoSize := False;
  CancelInstallButtonCaption.Color := ButtonSurfaceColor;
  CancelInstallButtonCaption.Font.Color := ButtonCyanColor;
  CancelInstallButtonCaption.Font.Name := 'Segoe UI';
  CancelInstallButtonCaption.Font.Size := 9;
  CancelInstallButtonCaption.Font.Style := [fsBold];
  CancelInstallButtonCaption.Transparent := True;
  CancelInstallButtonCaption.ShowAccelChar := False;
  CancelInstallButtonCaption.StyleElements := [];
  CancelInstallButtonCaption.Cursor := crHandPoint;
  CancelInstallButtonCaption.OnClick := @CancelInstallButtonOnClick;

  FinishButtonBorder := TBitmapImage.Create(WizardForm);
  InitializeButtonBorder(FinishButtonBorder);

  FinishButton := TLabel.Create(WizardForm);
  FinishButton.Parent := WizardForm;
  FinishButton.Caption := '';
  FinishButton.Alignment := taCenter;
  FinishButton.AutoSize := False;
  FinishButton.Color := ButtonSurfaceColor;
  FinishButton.Font.Color := ButtonCyanColor;
  FinishButton.Font.Name := 'Segoe UI';
  FinishButton.Font.Size := 9;
  FinishButton.Font.Style := [fsBold];
  FinishButton.Transparent := True;
  FinishButton.ShowAccelChar := False;
  FinishButton.StyleElements := [];
  FinishButton.Cursor := crHandPoint;
  FinishButton.OnClick := @FinishButtonOnClick;

  FinishButtonCaption := TLabel.Create(WizardForm);
  FinishButtonCaption.Parent := WizardForm;
  FinishButtonCaption.Caption := 'Finish';
  FinishButtonCaption.Alignment := taCenter;
  FinishButtonCaption.AutoSize := False;
  FinishButtonCaption.Color := ButtonSurfaceColor;
  FinishButtonCaption.Font.Color := ButtonCyanColor;
  FinishButtonCaption.Font.Name := 'Segoe UI';
  FinishButtonCaption.Font.Size := 9;
  FinishButtonCaption.Font.Style := [fsBold];
  FinishButtonCaption.Transparent := True;
  FinishButtonCaption.ShowAccelChar := False;
  FinishButtonCaption.StyleElements := [];
  FinishButtonCaption.Cursor := crHandPoint;
  FinishButtonCaption.OnClick := @FinishButtonOnClick;

  InstallProgressTrack := TBitmapImage.Create(WizardForm);
  InstallProgressTrack.Parent := WizardForm;
  InstallProgressTrack.Left := ScaleX(30);
  InstallProgressTrack.Top := ScaleY(ProgressBarTop);
  InstallProgressTrack.Width := ScaleX(ProgressBarWidth);
  InstallProgressTrack.Height := ScaleY(ProgressBarHeight);
  InstallProgressTrack.Stretch := True;
  InstallProgressTrack.PngImage.LoadFromFile(
    ExpandConstant('{tmp}\progress_track.png')
  );

  InstallProgressFill := TBitmapImage.Create(WizardForm);
  InstallProgressFill.Parent := WizardForm;
  InstallProgressFill.Left := ScaleX(30);
  InstallProgressFill.Top := ScaleY(ProgressBarTop);
  InstallProgressFill.Width := ScaleX(1);
  InstallProgressFill.Height := ScaleY(ProgressBarHeight);
  InstallProgressFill.Stretch := True;
  InstallProgressFill.PngImage.LoadFromFile(
    ExpandConstant('{tmp}\progress_fill.png')
  );

  ProgressLabel := TNewStaticText.Create(WizardForm);
  ProgressLabel.Parent := WizardForm;
  ProgressLabel.Caption := '0%';
  ProgressLabel.Alignment := taCenter;
  ProgressLabel.Left := ScaleX(30);
  ProgressLabel.Top := ScaleY(ProgressLabelTop);
  ProgressLabel.Width := ScaleX(ProgressBarWidth);
  ProgressLabel.Height := ScaleY(18);
  ProgressLabel.Color := clBlack;
  ProgressLabel.Font.Name := 'Segoe UI';
  ProgressLabel.Font.Size := 10;
  ProgressLabel.Font.Style := [fsBold];
  ProgressLabel.Font.Color := clWhite;

  ShowInstallerControls(wpWelcome);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  if WizardSilent then
  begin
    Result := False;
    Exit;
  end;
  Result :=
    (PageID <> wpWelcome) and
    (PageID <> wpInstalling) and
    (PageID <> wpFinished);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  ShowInstallerControls(CurPageID);
  if CurPageID = wpInstalling then
  begin
    InstallProgressFill.Width := ScaleX(1);
    ProgressLabel.Caption := '0%';
    WizardForm.Repaint;
  end;
  if CurPageID = wpFinished then
  begin
    InstallProgressFill.Width := ScaleX(ProgressBarWidth);
    ProgressLabel.Caption := '100%';
    InstallProgressFill.Repaint;
    ProgressLabel.Repaint;
    Sleep(250);
    FinishButton.Visible := True;
    FinishButton.BringToFront;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    InstallProgressFill.Width := ScaleX(ProgressBarWidth);
    ProgressLabel.Caption := '100%';
    InstallProgressFill.Repaint;
    ProgressLabel.Repaint;
    Sleep(250);
  end;
end;

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
begin
  if MaxProgress > 0 then
    InstallProgressFill.Width :=
      ScaleX((ProgressBarWidth * CurProgress) div MaxProgress)
  else
    InstallProgressFill.Width := ScaleX(1);
  if MaxProgress > 0 then
    ProgressLabel.Caption :=
      IntToStr((CurProgress * 100) div MaxProgress) + '%'
  else
    ProgressLabel.Caption := '0%';
  InstallProgressFill.Repaint;
  ProgressLabel.Repaint;
  Sleep(25);
end;
